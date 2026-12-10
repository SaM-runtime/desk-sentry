"""Application entry point: wires engine, windows, tray and alert responses."""

from __future__ import annotations

import argparse
import contextlib
import logging
import math
import os
import platform
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime
from functools import cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import cast

from PySide6.QtCore import QCoreApplication, QObject, QRect, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QScreen
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon, QWidget

from desk_sentry import __version__, actions, config, dpapi, meeting, schedule, startup
from desk_sentry.build_info import get_build_info
from desk_sentry.config import Settings
from desk_sentry.detector import Box, PersonDetector
from desk_sentry.diagnostics import DiagnosticsLog
from desk_sentry.engine import Engine, Snapshot, _diagnostic_trace
from desk_sentry.faces import FaceEmbedder
from desk_sentry.health import HealthState
from desk_sentry.hotkey import HIDE_HOTKEY_ID, GlobalHotkey, conflicts
from desk_sentry.hotkey import parse as parse_hotkey
from desk_sentry.lifecycle import EndSessionFilter, SingleInstanceMutex
from desk_sentry.people import Level, PeopleBook
from desk_sentry.sentry import Role, Status, Zone
from desk_sentry.stats import AlertStats
from desk_sentry.ui import theme
from desk_sentry.ui.bubble import StatusBubble
from desk_sentry.ui.curtain import CurtainGroup
from desk_sentry.ui.discreet import DiscreetCue
from desk_sentry.ui.history import AlertHistory, HistoryItem, HistoryWindow, thumbnail_image
from desk_sentry.ui.main_window import MainWindow, resolve_mirror_screen
from desk_sentry.ui.mini_mirror import MiniMirror
from desk_sentry.ui.overlays import POPUP_ALERT_STATUSES, EdgeFlashGroup, MirrorPopup
from desk_sentry.ui.people import LabelDialog
from desk_sentry.ui.scenery import SceneryStrip
from desk_sentry.ui.visits import VisitWindow, visits_summary
from desk_sentry.update_check import (
    AvailableRelease,
    UpdateCheckResult,
    check_for_update,
    is_newer_version,
)
from desk_sentry.visits import VisitLog

MODEL_NAME = "object_detection_nanodet_2022nov.onnx"
INSTANCE_NAME = "desk-sentry-v2-instance"
WM_TIMECHANGE = 0x001E
SCHEDULE_RESYNC_MS = 300_000
TRAY_MENU_STYLE = f"""
QMenu {{ background: {theme.SURFACE}; color: {theme.TEXT}; border: 1px solid {theme.BORDER}; }}
QMenu::item {{ padding: {theme.D["space_8"]}px {theme.D["space_14"]}px; }}
QMenu::item:selected {{ background: {theme.RAISED}; }}
QMenu::item:disabled {{ color: {theme.TEXT_3}; }}
"""
_NEW_SETTINGS_OUTSIDE_DIAGNOSTICS = frozenset(
    {
        "away_action",
        "away_minutes",
        "mirror_onboarded",
        "tour_done",
        "mirror_screen",
        "away_guard",
        "away_guard_save",
        "away_guard_keep_days",
        "away_guard_when_locked",
        "away_guard_seen_at",
        "camera_mode",
        "camera_id",
        "camera_name",
        "auto_yield_camera",
        "hide_hotkey_style",
        "pause_when_locked",
        "schedule_enabled",
        "schedule_start",
        "schedule_end",
        "schedule_days",
        "discreet",
        "discreet_cue",
        "discreet_corner",
        "discreet_screen_mode",
        "discreet_screens",
        "disguise",
        "bubble_position",
        "scenery",
        "scenery_position",
        "window_geometry",
        "cover_app",
        "mark_false_hotkey",
        "mark_real_hotkey",
        "schema_version",
        "update_check_enabled",
        "update_last_checked",
        "update_ignored_version",
        "update_last_status",
        "update_latest_version",
        "update_release_url",
        "_extra_settings",
    }
)


def _disguised(settings: Settings) -> bool:
    """The disguise only exists on top of discreet mode."""

    return settings.discreet and settings.disguise


def _diagnostics_settings(settings: Settings) -> dict[str, object]:
    """Keep the existing settings-log schema; only paused.reason is added by task 05."""
    return {k: v for k, v in asdict(settings).items() if k not in _NEW_SETTINGS_OUTSIDE_DIAGNOSTICS}


def _execution_mode(executable: Path | None = None) -> str:
    """Describe how Desk Sentry was launched without exposing its path."""

    runtime = Path(sys.executable) if executable is None else executable
    runtime_root = runtime.resolve().parent.parent
    if (runtime_root / "unins000.exe").is_file():
        return "安裝版"
    if (runtime_root / "啟動 Desk Sentry.cmd").is_file():
        return "免安裝"
    return "原始碼"


@cache
def _process_execution_mode() -> str:
    """Classify the fixed runtime once, outside repeated status work."""
    return _execution_mode()


def _error_type(value: str | None) -> str | None:
    """Accept an exception type only; never copy an error message into diagnostics."""

    if value is None:
        return None
    candidate = value.rsplit(".", 1)[-1]
    return candidate if candidate.isidentifier() else "UnknownError"


def model_path() -> Path:
    """Resolve models beside the source/app directory, independent of the working directory."""

    return Path(__file__).resolve().parents[2] / "models" / MODEL_NAME


class _Bridge(QObject):
    """Carries engine callbacks (background thread) onto the Qt thread."""

    snapshot = Signal(object)
    zone = Signal(object)
    meeting = Signal(bool)
    update_result = Signal(object)


class _MonitoringFilter(schedule._SessionFilter):
    """Use the session-notification entry point for wall-clock changes as well."""

    def __init__(
        self, hwnd: int, on_locked: Callable[[bool], None], on_time_change: Callable[[], None]
    ) -> None:
        super().__init__(hwnd, on_locked)
        self._on_time_change = on_time_change

    def nativeEventFilter(self, event_type: object, message: int) -> tuple[bool, int]:  # noqa: N802
        try:
            address = int(message)
        except (TypeError, ValueError):
            return False, 0
        if not address:
            return False, 0
        msg = schedule._Message.from_address(address)
        if int(msg.hwnd or 0) == self._hwnd and msg.message == WM_TIMECHANGE:
            self._on_time_change()
            return False, 0  # Also allow Qt to process its own clock-change notification.
        return super().nativeEventFilter(event_type, message)


class _MonitoringNotifications(schedule.SessionNotifications):
    """Extend the registered WTS filter locally, leaving schedule.py unchanged."""

    def __init__(
        self,
        on_locked: Callable[[bool], None],
        on_time_change: Callable[[], None],
        backend: schedule.SessionBackend | None = None,
    ) -> None:
        super().__init__(on_locked, backend)
        self._on_time_change = on_time_change

    def install(self, app: QCoreApplication, hwnd: int) -> bool:
        if not super().install(app, hwnd):
            return False
        if isinstance(self._filter, _MonitoringFilter):
            return True
        original = self._filter
        assert original is not None
        event_filter = _MonitoringFilter(hwnd, self._on_locked, self._on_time_change)
        app.removeNativeEventFilter(original)
        try:
            app.installNativeEventFilter(event_filter)
        except Exception:
            app.installNativeEventFilter(original)
            raise
        self._filter = event_filter
        return True


class _ObservedEvadePlan(actions.EvadePlan):
    """Reconfirm interrupted pending alerts without resetting executed/cooldown state."""

    def __init__(self) -> None:
        super().__init__()
        self._interrupted_pending = False

    def update(
        self, raw_status: str, now: float, *, alert_started: bool = False, eligible: bool = False
    ) -> bool:
        if raw_status in (Status.NO_CAMERA, Status.ERROR):
            self._interrupted_pending |= self._pending_since is not None
            return False
        if raw_status in (Status.ALERT, Status.APPROACHING) and self._interrupted_pending:
            if not alert_started:
                self._pending_since = now
            self._interrupted_pending = False
        elif raw_status in (Status.CLEAR, Status.AWAY, Status.PAUSED):
            self._interrupted_pending = False
        # WATCHING may be the first restored frame (a new track awaiting its
        # second hit). Keep recovery eligibility for the ensuing continuation.
        return super().update(raw_status, now, alert_started=alert_started, eligible=eligible)

    def cancel(self) -> None:
        self._interrupted_pending = False
        super().cancel()


class DeskSentryApp:
    def __init__(self, app: QApplication, settings_path: Path, *, start_hidden: bool) -> None:
        self._app = app
        self._path = settings_path
        self._build_info = get_build_info()
        self._available_update: AvailableRelease | None = None
        self._update_busy = False
        self._updates_enabled = False
        self._quitting = False
        self._shutdown_started = False
        settings = config.load(settings_path)
        if settings.update_last_status in ("available", "ignored"):
            try:
                current = self._build_info.display_version.split("+", 1)[0]
                if not is_newer_version(settings.update_latest_version, current):
                    settings = replace(settings, update_last_status="latest")
                    config.save(settings, settings_path)
            except (ValueError, OSError) as error:
                logging.getLogger(__name__).info("Cannot reconcile cached update state: %s", error)
        self._wall_now = datetime.now
        self._locked = False
        self._meeting_active = False
        self._manual_yield = False
        self._camera_mode = settings.camera_mode
        self._camera_backend = "pending" if settings.camera_mode == "auto" else "exclusive"
        self._camera_backend_detail = ""
        self._camera_subtype = ""
        self._camera_width = 0
        self._camera_height = 0
        self._camera_fps = 0.0
        self._camera_nominal_fps = 0.0
        self._last_camera_error: str | None = None
        self._camera_unresponsive = False
        self._camera_release_failed = False
        self._effective_armed = settings.armed
        self._pause_reason: str | None = None
        self._pause_ack_reason: str | None = None
        self._pause_request = 0
        self._away_plan = actions.AwayPlan()
        self.stats = AlertStats(settings_path.parent / "alert-stats.json", clock=self._wall_now)
        self._stats_day = self._wall_now().date()
        self._stats_hour = self._wall_now().hour
        self._stats_error_logged = False
        self._health_state = HealthState.OK
        self._last_alert_ts: float | None = None
        self._evade_plan = _ObservedEvadePlan()
        self._foreground_plan = actions.ForegroundPlan()
        self._manual_cover_previous: int | None = None
        self._cover_failures_logged: set[tuple[str, str]] = set()
        self._latest_snapshot = Snapshot(Status.PAUSED)
        self._discreet_active = settings.discreet
        self._mini_before_discreet = False
        self.discreet_cue = DiscreetCue(
            cue="none",
            on_fallback=lambda: self._log(
                "error", error="Discreet cue screens unavailable; using primary screen"
            ),
        )
        self._bridge = _Bridge()
        self.people = PeopleBook(settings_path.parent / "people.bin")
        self.people.load()
        self.window = MainWindow(
            settings,
            self._on_settings,
            screen_catalog=self.discreet_cue.catalog,
            autostart=(startup.is_enabled, startup.set_enabled),
            list_apps=lambda: [(w.exe, w.title) for w in actions.list_app_windows()],
            people=self.people,
            display_version=self._build_info.display_version,
        )
        self.window.on_check_updates = lambda: self.check_updates(manual=True)
        self.window.on_open_update = self._open_update
        self.window.on_skip_update = self._skip_update
        if (
            settings.update_last_status == "available"
            and settings.update_latest_version != settings.update_ignored_version
            and "+" not in self._build_info.display_version
        ):
            from desk_sentry.project import GITHUB_REPOSITORY

            if settings.update_release_url.startswith(
                f"https://github.com/{GITHUB_REPOSITORY}/releases/tag/"
            ):
                self._available_update = AvailableRelease(
                    settings.update_latest_version, settings.update_release_url
                )
        self.window.on_people_changed = self._people_changed
        self.popup = MirrorPopup(screen_provider=self._mirror_screen)
        self.window.mirror_screen_changed.connect(self.popup.realign_if_visible)
        self.discreet_cue.catalog.changed.connect(self.popup.realign_if_visible)
        self.mini = MiniMirror()
        # 系統狀態 bubble: the only surface on screen while disguised.
        self.bubble = StatusBubble()
        self.bubble.on_open = self.show_window
        self.bubble.on_peek = self.peek
        self.bubble.on_toggle_paused = self.window.toggle_armed
        self.bubble.on_hide = self._dismiss_bubble
        self.bubble.on_quit = self.quit
        self.bubble.on_position = lambda position: self.window.update_settings(
            bubble_position=position
        )
        # 桌面佈景: the people behind the user as small figures, no picture.
        self.scenery = SceneryStrip()
        self.scenery.on_open = self.show_window
        self.scenery.on_peek = self.peek
        self.scenery.on_toggle_paused = self.window.toggle_armed
        self.scenery.on_hide = self._dismiss_scenery
        self.scenery.on_quit = self.quit
        self.scenery.on_position = lambda position: self.window.update_settings(
            scenery_position=position
        )
        self._scenery_dismissed = False
        self._bubble_dismissed = False
        self._bubble_preview_only = False
        self._peeking = False
        self._logged_modes = (
            settings.discreet,
            _disguised(settings),
            settings.discreet and settings.scenery,
        )
        self.window.on_preview_bubble = self.preview_bubble
        self.window.on_page_changed = lambda page: self._log_ui("page", page=page)
        self.window.on_user_moved = self._follow_window
        self.window.on_tour_finished = lambda completed: self._log_ui("tour", completed=completed)
        self.bubble.on_expanded = lambda expanded: self._log_ui("bubble_expanded", on=expanded)
        self._curtain_mini_was_visible = False
        self.curtain = CurtainGroup(mirror=self.mini, on_hidden=self._curtain_hidden)
        self.mini.on_expand = self.exit_compact
        self.mini.on_toggle_armed = self.window.toggle_armed
        self.mini.on_close = self._mini_to_tray
        self.mini.on_geometry = lambda g: self.window.update_settings(compact_geometry=g)
        self.window.on_compact = self.enter_compact
        self.window.on_history = lambda: self.open_history(self.window)
        self.mini.on_history = lambda: self.open_history(self.mini)
        # Alert thumbnails: memory only, dropped on exit.
        self.history = AlertHistory()
        self.history.on_change = self._history_changed
        self._history_window: HistoryWindow | None = None  # created on first open
        # 離座紀錄: DPAPI-encrypted photos of people seen while the user was away.
        self.visits = VisitLog(
            settings_path.parent / "visits",
            protect=dpapi.protect if dpapi.available() else None,
            unprotect=dpapi.unprotect if dpapi.available() else None,
        )
        self.visits.configure(
            save=settings.away_guard_save, retention_days=settings.away_guard_keep_days
        )
        try:
            self.visits.load()  # only reads when saving is switched on
        except OSError as error:
            logging.getLogger(__name__).info("Cannot read visit photos: %s", error)
        self.visits.on_change = self._visits_changed
        self._visit_window: VisitWindow | None = None
        self.window.on_open_visits = self.open_visits
        self.window.on_retry_camera = self.retry_camera
        self._escalated = False
        self.hotkey = GlobalHotkey(self.toggle_mini)
        self.hotkey.install(app)
        self.hotkey.set(settings.mirror_hotkey)
        self.window.on_hotkey = self.hotkey.set
        self._hide_toggle = actions.HideToggle()
        self._restore_plan = actions.RestorePlan()
        self.hide_hotkey = GlobalHotkey(self.toggle_hidden_windows, registration_id=HIDE_HOTKEY_ID)
        self.hide_hotkey.install(app)
        if not self._set_hide_hotkey(settings.hide_hotkey):
            self.window.hide_hotkey_hint.setText("快捷鍵已被其他程式使用")
        self.window.on_hide_hotkey = self._set_hide_hotkey
        self.mark_false_hotkey = GlobalHotkey(
            lambda: self.mark("false_alarm"), registration_id=HIDE_HOTKEY_ID + 1
        )
        self.mark_real_hotkey = GlobalHotkey(
            lambda: self.mark("real"), registration_id=HIDE_HOTKEY_ID + 2
        )
        for kind, text in (
            ("false_alarm", settings.mark_false_hotkey),
            ("real", settings.mark_real_hotkey),
        ):
            if not self._set_mark_hotkey(kind, text):
                self.window.set_mark_hotkey_unavailable(kind)
        self.window.on_mark_hotkey = self._set_mark_hotkey
        self.flash = EdgeFlashGroup()
        self._apply_popup(settings)
        self._last_status: Status | None = None
        self._diagnostics = DiagnosticsLog(config.diagnostics_dir(settings_path))
        try:
            self.stats.prune()
        except Exception as error:
            self._log_stats_error(error)
        self.window.on_open_diagnostics = self.open_diagnostics
        self.popup.on_dismissed = lambda: self._log("popup_dismissed")
        self.popup.on_disabled = self._disable_popup
        self.window.on_preview_mirror = self._preview_mirror

        self.tray = QSystemTrayIcon(theme.app_icon(), app)
        menu = QMenu()
        menu.setStyleSheet(TRAY_MENU_STYLE)
        self._open_action = menu.addAction("顯示設定視窗", self.exit_compact)
        self._compact_action = menu.addAction("小鏡子模式", self.enter_compact)
        self._bubble_action = menu.addAction("顯示小工具", self._restore_bubble)
        self._bubble_action.setVisible(False)
        self._history_action = menu.addAction("最近提醒", lambda: self.open_history(None))
        self._visits_action = menu.addAction("離座紀錄", self.open_visits)
        self._arm_action = menu.addAction("", self.window.toggle_armed)
        self._yield_camera_action = menu.addAction("", self.toggle_camera_yield)
        self._pause_info = menu.addAction("")
        self._pause_info.setEnabled(False)
        self._pause_info.setVisible(False)
        # A way out of discreet mode that never depends on finding the settings.
        self._discreet_off_action = menu.addAction("關閉低調模式", self.leave_discreet)
        self._discreet_off_action.setVisible(settings.discreet)
        menu.addSeparator()
        # Rarely used feedback stays one level down so the menu reads at a glance.
        report = menu.addMenu("回報提醒不準")
        report.setStyleSheet(TRAY_MENU_STYLE)
        report.addAction("剛才有人經過卻沒提醒", lambda: self.mark("missed_alert"))
        report.addAction("剛才沒人卻提醒了", lambda: self.mark("false_alert"))
        self._report_menu = report
        menu.addSeparator()
        self._update_action = menu.addAction("", self._open_update)
        self._skip_update_action = menu.addAction("略過此版本", self._skip_update)
        self._update_action.setVisible(False)
        self._skip_update_action.setVisible(False)
        self._quit_action = menu.addAction("結束 Desk Sentry", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray)
        self.tray.messageClicked.connect(self._message_clicked)
        self._message_opens_visits = False
        self.tray.show()
        self._menu = menu
        self.window.on_preview_cue = self.preview_cue
        self._hint_shown = False
        self.window.on_hide_to_tray = self._hidden_to_tray
        self._render_tray(settings, Status.PAUSED)
        self._visits_changed()  # photos kept from an earlier session
        if self.people.load_error:
            self._notify(
                "Desk Sentry",
                "「認得的人」資料無法讀取（可能換了 Windows 帳號），目前從空白開始。",
                theme.app_icon(),
                5000,
            )

        self._bridge.snapshot.connect(self._on_snapshot)
        self._bridge.zone.connect(self._on_zone)
        self._bridge.meeting.connect(self._meeting_changed)
        models = model_path().parent
        self.engine = Engine(
            PersonDetector(model_path()),
            settings,
            on_snapshot=self._bridge.snapshot.emit,
            on_zone_calibrated=self._bridge.zone.emit,
            faces_loader=lambda: FaceEmbedder(models) if FaceEmbedder.available(models) else None,
        )
        self.engine.set_people(self.people.snapshot())
        self._schedule_timer = QTimer(app)
        self._schedule_timer.setSingleShot(True)
        self._schedule_timer.timeout.connect(self._apply_monitoring)
        self._schedule_resync_timer = QTimer(app)
        self._schedule_resync_timer.setInterval(SCHEDULE_RESYNC_MS)
        self._schedule_resync_timer.timeout.connect(self._apply_monitoring)
        self._schedule_resync_timer.start()
        self._session_notifications = _MonitoringNotifications(
            self._session_changed, self._apply_monitoring
        )
        self._session_notifications.install(app, int(self.window.winId()))
        self._apply_diagnostics(settings)
        self._sync_discreet_presentation(settings)
        self._start_camera_monitoring()
        app.aboutToQuit.connect(self.shutdown_now)
        app.aboutToQuit.connect(self._meeting_monitor.stop)
        app.aboutToQuit.connect(self._session_notifications.close)
        app.aboutToQuit.connect(self._schedule_resync_timer.stop)
        app.aboutToQuit.connect(self.discreet_cue.close)
        self._bridge.update_result.connect(self._update_finished)
        self._update_timer = QTimer(self.window)
        self._update_timer.setInterval(24 * 60 * 60 * 1000)
        self._update_timer.timeout.connect(self.check_updates)
        self._configure_updates()
        self._refresh_update_prompt()
        if not start_hidden and not settings.discreet:
            self.show_current()

    # ------------------------------------------------------------ callbacks
    def _on_settings(self, settings: Settings) -> None:
        previous_camera_mode = self._camera_mode
        self._camera_mode = settings.camera_mode
        if settings.camera_mode != previous_camera_mode:
            self._camera_backend = "pending" if settings.camera_mode == "auto" else "exclusive"
        config.save(settings, self._path)
        self._apply_diagnostics(settings)
        self._log("settings", **_diagnostics_settings(settings))
        modes = (settings.discreet, _disguised(settings), settings.discreet and settings.scenery)
        previous_modes = getattr(self, "_logged_modes", None)
        self._logged_modes = modes
        if previous_modes is not None and modes != previous_modes:
            self._log_ui("mode", discreet=modes[0], disguise=modes[1], scenery=modes[2])
        self._apply_monitoring()
        self._apply_popup(settings)
        self._sync_discreet_presentation(settings)
        if hasattr(self, "mark_false_hotkey"):
            self._set_mark_hotkey("false_alarm", settings.mark_false_hotkey)
            self._set_mark_hotkey("real", settings.mark_real_hotkey)
        self._render_tray(settings, self._last_status or Status.PAUSED)
        if hasattr(self, "visits"):
            was_saving = self.visits.persistent
            self.visits.configure(
                save=settings.away_guard_save, retention_days=settings.away_guard_keep_days
            )
            if self.visits.persistent and not was_saving:
                with contextlib.suppress(OSError):
                    self.visits.load()
            self._visits_changed()
        if hasattr(self, "_update_timer"):
            self._configure_updates()

    def _configure_updates(self) -> None:
        enabled = self.window.settings.update_check_enabled
        previous, self._updates_enabled = self._updates_enabled, enabled
        if not enabled:
            self._update_timer.stop()
            self._refresh_update_prompt()
        elif not previous:
            self._update_timer.start()
            self.check_updates()

    def check_updates(self, *, manual: bool = False) -> None:
        settings = self.window.settings
        if (
            (not manual and not settings.update_check_enabled)
            or self._update_busy
            or self._quitting
        ):
            return
        self._update_busy = True
        self.window.set_update_checking(True)
        version = self._build_info.display_version

        def work() -> None:
            result = check_for_update(
                version,
                self._updates_enabled,
                settings.update_last_checked,
                settings.update_ignored_version,
                manual=manual,
            )
            if not self._quitting:
                self._bridge.update_result.emit(result)

        threading.Thread(target=work, name="DeskSentry-update", daemon=True).start()

    def _update_finished(self, result: UpdateCheckResult) -> None:
        self._update_busy = False
        if self._quitting:
            return
        self.window.set_update_checking(False)
        if result.attempted:
            settings = self.window.settings
            latest = result.latest or result.available
            status = result.status
            self._available_update = result.available
            if result.available and result.available.version == settings.update_ignored_version:
                status, self._available_update = "ignored", None
            self.window.update_settings(
                update_last_checked=result.checked_at,
                update_last_status=status,
                update_latest_version=latest.version if latest else "",
                update_release_url=latest.url if latest else "",
            )
        self._refresh_update_prompt()

    def _refresh_update_prompt(self) -> None:
        release = self._available_update
        self._update_action.setVisible(release is not None)
        self._skip_update_action.setVisible(release is not None)
        self._render_tray(self.window.settings, self._last_status or Status.PAUSED)

    def _open_update(self) -> None:
        if self._available_update is not None:
            QDesktopServices.openUrl(QUrl(self._available_update.url))

    def _skip_update(self) -> None:
        if self._available_update is not None:
            version = self._available_update.version
            self._available_update = None
            self.window.update_settings(
                update_ignored_version=version, update_last_status="ignored"
            )
            self._refresh_update_prompt()

    def leave_discreet(self) -> None:
        """Turn discreet mode off from the tray, then show the familiar window."""

        self.window.update_settings(discreet=False)
        self.show_current()

    def _sync_discreet_presentation(self, settings: Settings) -> None:
        if hasattr(self, "_compact_action"):
            self._compact_action.setVisible(not settings.discreet)
        if hasattr(self, "_discreet_off_action"):
            self._discreet_off_action.setVisible(settings.discreet)
        self._sync_bubble(settings)
        previous = self._discreet_active
        if not settings.discreet and not previous:
            return
        if settings.discreet:
            if not previous:
                self._mini_before_discreet = self.mini.isVisible()
                try:
                    actions.stop_alert_sound()
                except RuntimeError as error:
                    # A failing audio driver must not prevent hiding the camera surfaces.
                    logging.getLogger(__name__).warning(
                        "Could not stop pending alert tone: %s", error
                    )
            self.mini.hide()
            self.popup.hide()
            self.flash.hide()
            self.engine.preview_wanted = False
            self.discreet_cue.configure(
                "none" if self._bubble_is_cue(settings) else settings.discreet_cue,
                settings.discreet_corner,
                settings.discreet_screen_mode,
                settings.discreet_screens,
            )
            self.discreet_cue.update_status(self._latest_snapshot.status)
        else:
            self.discreet_cue.hide()
            if self._mini_before_discreet:
                self.mini.restore(settings.compact_geometry)
                self.mini.armed = settings.armed
                self.mini.set_snapshot(self._latest_snapshot)
                self.mini.show()
                self.mini.raise_()
        self._discreet_active = settings.discreet
        self.curtain.set_discreet(settings.discreet)
        if self._history_window is not None:
            self._history_window.set_discreet(settings.discreet)

    # ---------------------------------------------------------------- bubble
    def _sync_scenery(self, settings: Settings) -> None:
        scenery = getattr(self, "scenery", None)
        if scenery is None:
            return
        wanted = settings.discreet and settings.scenery
        if not wanted:
            self._scenery_dismissed = False
            scenery.hide()
        elif not self._scenery_dismissed:
            scenery.paused = not settings.armed
            if not scenery.isVisible():
                scenery.restore(settings.scenery_position, area=self._window_area())
                scenery.show()
            snap = self._latest_snapshot
            scenery.set_scene(snap.tracks, self._bubble_status(snap.status))

    def _dismiss_scenery(self) -> None:
        self._scenery_dismissed = True
        self.scenery.hide()
        self._log_ui("scenery_hidden")
        self._sync_discreet_presentation(self.window.settings)

    def _sync_bubble(self, settings: Settings) -> None:
        self._sync_scenery(settings)
        if not hasattr(self, "bubble"):
            return
        disguised = _disguised(settings)
        if not disguised:
            self._bubble_dismissed = False
            if not self._bubble_preview_only:
                self.bubble.hide()
        elif not self._bubble_dismissed:
            self._bubble_preview_only = False
            self.bubble.paused = not settings.armed
            if not self.bubble.isVisible():
                self.bubble.restore(settings.bubble_position, area=self._window_area())
                self.bubble.show()
            if not self.bubble.demo_running:
                self.bubble.set_status(self._bubble_status(self._latest_snapshot.status))
        if hasattr(self, "_bubble_action"):
            self._bubble_action.setVisible(self._floating_dismissed(settings))

    def _floating_dismissed(self, settings: Settings) -> bool:
        """A widget the user put away that the tray's 顯示小工具 can bring back."""

        return (_disguised(settings) and getattr(self, "_bubble_dismissed", False)) or (
            settings.discreet and settings.scenery and getattr(self, "_scenery_dismissed", False)
        )

    def _bubble_status(self, status: Status) -> Status:
        """Grey whenever nothing is really being watched.

        The disguised tray no longer says 偵測中斷, so the LED is the only
        place a pause or a failed detector can show.
        """

        if not self._effective_armed or self._health_state is HealthState.DEGRADED:
            return Status.PAUSED
        return status

    def _bubble_is_cue(self, settings: Settings) -> bool:
        """The LED replaces the corner dot or line while the bubble is on screen."""

        bubble = _disguised(settings) and not getattr(self, "_bubble_dismissed", False)
        scenery = (
            settings.discreet
            and settings.scenery
            and not getattr(self, "_scenery_dismissed", False)
        )
        return bubble or scenery

    def _log_ui(self, event: str, **fields: object) -> None:
        """Record what the user did with the interface, for debugging a test run.

        Labels and flags only: page keys, on/off, which surface. Never text the
        user typed, window titles, positions on screen or anything from a frame.
        Goes to the opt-in diagnostics log and, as one line, to app.log.
        """

        self._log("ui", event=event, **fields)
        detail = " ".join(f"{key}={value}" for key, value in fields.items())
        logging.getLogger(__name__).info("ui %s %s", event, detail)

    def _dismiss_bubble(self) -> None:
        """隱藏小工具: gone until the tray brings it back or the disguise restarts."""

        self._bubble_dismissed = True
        self.bubble.hide()
        self._log_ui("bubble_hidden")
        # With the bubble put away the corner dot or line is the cue again.
        self._sync_discreet_presentation(self.window.settings)

    def _restore_bubble(self) -> None:
        self._bubble_dismissed = False
        self._scenery_dismissed = False
        self._log_ui("bubble_restored")
        self._sync_discreet_presentation(self.window.settings)

    def preview_bubble(self) -> None:
        """Settings button: show the bubble and walk its LED through every colour."""

        if self.bubble.demo_running:
            return
        settings = self.window.settings
        area = self._window_area()
        was_visible = self.bubble.isVisible()
        if not was_visible:
            self._bubble_preview_only = not _disguised(settings)
            self.bubble.restore(settings.bubble_position, area=area)
            self.bubble.show()
        # Bring it to the screen the settings window is on for the preview:
        # it may live on a monitor the user is not looking at right now.
        self._bubble_preview_moved = area is not None and not area.intersects(
            self.bubble.geometry()
        )
        if self._bubble_preview_moved and area is not None:
            self.bubble.place_in(area)
        self._log_ui("bubble_preview", was_visible=was_visible, moved=self._bubble_preview_moved)
        self.bubble.raise_()
        self.bubble.demo(on_finished=self._bubble_preview_finished)

    def _follow_window(self) -> None:
        """Bring the floating widgets to the screen the main window is on.

        Runs when the user finishes dragging the window and when it is opened:
        on a desk with several monitors a bubble left on another screen is as
        good as lost.
        """

        area = self._window_area()
        if area is None:
            return
        for name, key in (("bubble", "bubble_position"), ("scenery", "scenery_position")):
            widget = getattr(self, name, None)
            if widget is None or not widget.isVisible():
                continue
            position = widget.follow(area)
            if position is not None:
                self._log_ui("followed_window", widget=name)
                self.window.update_settings(**{key: position})

    def _window_area(self) -> QRect | None:
        """The screen the main window is on, when it is on one."""

        if not self.window.isVisible():
            return None
        screen = self.window.screen()
        return screen.availableGeometry() if screen is not None else None

    def _bubble_preview_finished(self) -> None:
        if self._bubble_preview_only:
            self._bubble_preview_only = False
            self.bubble.hide()
        elif getattr(self, "_bubble_preview_moved", False):
            self.bubble.restore(self.window.settings.bubble_position, area=self._window_area())
        self._bubble_preview_moved = False
        self._sync_bubble(self.window.settings)

    def peek(self) -> None:
        """Double-click on the bubble: show the camera picture for a moment."""

        if not self._effective_armed:
            self._log_ui("peek", shown=False)
            return
        self._log_ui("peek", shown=True)
        self._peeking = True
        self.engine.preview_wanted = True
        self.popup.preview(self._latest_snapshot, show_source=False)

    def preview_cue(self, identify: bool = False) -> None:
        settings = self.window.settings
        self.discreet_cue.configure(
            settings.discreet_cue,
            settings.discreet_corner,
            settings.discreet_screen_mode,
            settings.discreet_screens,
        )
        self.discreet_cue.preview(3000 if identify else 1500, identify=identify)

    # ----------------------------------------------------------- diagnostics
    def _apply_diagnostics(self, settings: Settings) -> None:
        was_on = self.engine.diagnostics is not None
        self.engine.diagnostics = self._diagnostics if settings.diagnostics else None
        if settings.diagnostics and not was_on:
            self._diagnostics.write(
                "diagnostics_on", version=__version__, **_diagnostics_settings(settings)
            )

    def _log(self, kind: str, **fields: object) -> None:
        if self.window.settings.diagnostics:
            self._diagnostics.write(kind, **fields)

    def _notify(self, title: str, text: str, icon: QIcon, timeout_ms: int) -> None:
        tray = getattr(self, "tray", None)  # camera events can precede the tray icon
        if tray is not None and not self.window.settings.discreet:
            self._message_opens_visits = False
            tray.showMessage(title, text, icon, timeout_ms)

    def _explain_exclusive_camera(self) -> None:
        """Say once, in plain words, what to do when a meeting cannot get the camera."""

        if getattr(self, "_exclusive_hint_shown", False):
            return
        self._exclusive_hint_shown = True
        self._notify(
            "Desk Sentry 正在使用攝影機",
            "這支攝影機無法和其他程式共用。開會拿不到畫面時，"
            "右鍵系統匣圖示，選「暫時讓出攝影機」。",
            theme.app_icon(),
            8000,
        )

    def _message_clicked(self) -> None:
        if self._message_opens_visits:
            self._message_opens_visits = False
            self.open_visits()

    # ------------------------------------------------------------ away guard
    def _unseen_visits(self) -> int:
        return self.visits.unseen(self.window.settings.away_guard_seen_at)

    def _announce_visits(self) -> None:
        if not hasattr(self, "visits"):
            return  # session events can arrive while the app is still starting
        unseen = self._unseen_visits()
        if not unseen or self.window.settings.discreet:
            return
        self._notify(
            "Desk Sentry 離座紀錄",
            f"{visits_summary(unseen)}，點這裡查看照片。",
            theme.app_icon(),
            8000,
        )
        self._message_opens_visits = True

    def _visits_changed(self) -> None:
        unseen = self._unseen_visits()
        self.window.set_unseen_visits(unseen)
        if hasattr(self, "_visits_action"):
            count = len(self.visits)
            self._visits_action.setText(f"離座紀錄（{unseen} 則新）" if unseen else "離座紀錄")
            self._visits_action.setVisible(
                (self.window.settings.away_guard or count > 0)
                and not _disguised(self.window.settings)
            )
        if self._visit_window is not None and self._visit_window.isVisible():
            self._visit_window.refresh()

    def open_visits(self) -> None:
        self.visits.expire()
        if self._visit_window is None:
            self._visit_window = VisitWindow(self.visits)
            self._visit_window.on_cleared = self._visits_changed
        self._visit_window.open()
        self.window.update_settings(away_guard_seen_at=self._wall_now().timestamp())

    def mark(self, kind: str) -> None:
        if kind in ("false_alarm", "real"):
            if self.window.settings.diagnostics:
                alert_ts = self._last_alert_ts
                now = self._wall_now().timestamp()
                self._diagnostics.write(
                    "marker",
                    marker=kind,
                    status=str(self._last_status),
                    alert_ts=alert_ts,
                    age_s=max(0.0, now - alert_ts) if alert_ts is not None else None,
                )
                if self.window.settings.discreet:
                    self.discreet_cue.pulse_feedback()
            elif not getattr(self, "_mark_hint_shown", False):
                # Pressing the shortcut used to do nothing at all without the
                # log; say so once instead of leaving the user guessing.
                self._mark_hint_shown = True
                self._notify(
                    "Desk Sentry",
                    "標記快捷鍵需要先開啟「系統」頁的「診斷記錄」才會記下。",
                    theme.app_icon(),
                    5000,
                )
            return
        if not self.window.settings.diagnostics:
            self._notify(
                "Desk Sentry",
                "請先在設定的「系統」開啟診斷記錄，標記才會被記下。",
                theme.app_icon(),
                4000,
            )
            return
        self._diagnostics.write("marker", marker=kind, status=str(self._last_status))
        self._notify("Desk Sentry", "已標記，感謝回報。", theme.app_icon(), 2000)

    def open_diagnostics(self) -> None:
        folder = self._diagnostics.folder
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(folder)  # noqa: S606 - opens Explorer on our own folder

    def _on_zone(self, zone: Zone) -> None:
        self._log("self_calibrated", self_zone=list(zone))
        self.window.set_self_zone(zone)
        config.save(self.window.settings, self._path)
        self._apply_monitoring()

    def _session_changed(self, locked: bool) -> None:
        was_locked = self._locked
        self._locked = locked
        if was_locked and not locked:
            # Only the owner can unlock: the right moment to tell them, never
            # while whoever sat down at an unlocked desk might be reading.
            self._announce_visits()
        self._apply_monitoring()

    def _meeting_changed(self, active: bool) -> None:
        self._meeting_active = active
        self._apply_monitoring()

    def _start_camera_monitoring(self) -> None:
        """Synchronize meeting state before starting any camera worker."""

        self._meeting_monitor = meeting.MeetingMonitor(self._bridge.meeting.emit)
        self._meeting_monitor.poll_once()
        # The monitor's signal is queued onto Qt. Apply its initial state
        # synchronously so an already-active meeting wins before Camera starts.
        self._meeting_active = self._meeting_monitor.active
        self._apply_monitoring()
        self.engine.start()
        self._meeting_monitor.start()

    def retry_camera(self) -> None:
        """「立即重試」 on the no-camera screen: reconnect without the retry delay."""

        self.engine.retry_camera()

    def toggle_camera_yield(self) -> None:
        """Keep the camera released until the user explicitly restores it."""

        self._manual_yield = not self._manual_yield
        self._apply_monitoring()

    def _apply_monitoring(self) -> None:
        settings = self.window.settings
        self.engine.set_exclusive_allowed(not (self._meeting_active and settings.auto_yield_camera))
        now = self._wall_now()
        in_schedule = not settings.schedule_enabled or schedule.in_window(
            now,
            settings.schedule_start,
            settings.schedule_end,
            settings.schedule_days,
        )
        previous_reason = self._pause_reason
        camera_backend = self._camera_backend
        if not settings.armed:
            reason = "manual"
        elif self._manual_yield:
            reason = "manual_yield"
        elif (
            self._locked
            and settings.pause_when_locked
            and not (settings.away_guard and settings.away_guard_when_locked)
        ):
            reason = "locked"
        elif not in_schedule:
            reason = "schedule"
        elif (
            self._meeting_active
            and settings.auto_yield_camera
            and camera_backend in ("exclusive", "yielded")
        ):
            reason = "meeting"
        else:
            reason = None
        self._pause_reason = reason
        self._effective_armed = reason is None
        if reason != previous_reason:
            self._pause_ack_reason = None
        if not self._effective_armed:
            self._health_state = HealthState.OK
            self._evade_plan.cancel()
        pause_request = self.engine.apply(
            replace(settings, armed=self._effective_armed),
            pause_reason=self._pause_reason or "manual",
        )
        self._pause_request = pause_request if type(pause_request) is int else 0
        self._schedule_timer.stop()
        boundary: datetime | None = None
        if settings.schedule_enabled:
            boundary = schedule.next_boundary(
                now,
                settings.schedule_start,
                settings.schedule_end,
                settings.schedule_days,
            )
            if boundary is not None:
                self._schedule_timer.start(
                    max(1, math.ceil((boundary - now).total_seconds() * 1000))
                )
        self.window.set_pause_reason(
            self._pause_reason,
            now=now,
            next_start=boundary if self._pause_reason == "schedule" else None,
            acknowledged=(
                self._pause_reason not in ("meeting", "manual_yield")
                or self._pause_ack_reason == self._pause_reason
            ),
        )
        if settings.discreet and not self._effective_armed:
            self.discreet_cue.update_status(Status.PAUSED)
        self._sync_bubble(settings)
        status = (self._last_status or Status.PAUSED) if self._effective_armed else Status.PAUSED
        self._render_tray(settings, status)
        self._refresh_camera_presentation()

    def _record_stats(self, snap: Snapshot) -> None:
        stats = self.stats
        now = self._wall_now()
        day_changed = self._stats_day != now.date()
        hour_changed = self._stats_hour != now.hour
        if day_changed:
            stats.prune(now=now)
            self._stats_day = now.date()
        self._stats_hour = now.hour
        changed = stats.record(alert_started=snap.alert_started, continued=snap.continued, now=now)
        if (changed or day_changed or hour_changed) and self._history_window is not None:
            self._history_window.refresh()

    def _log_stats_error(self, error: Exception) -> None:
        if not self._stats_error_logged:
            self._stats_error_logged = True
            self._log("stats_error", error=str(error))

    def _on_snapshot(self, snap: Snapshot) -> None:
        settings = self.window.settings
        backend = snap.camera_backend
        if backend not in ("pending", "shared", "exclusive", "yielded"):
            backend = "pending"
        backend_changed = backend != self._camera_backend
        self._camera_backend = backend
        if backend_changed and backend == "exclusive":
            self._explain_exclusive_camera()
        self._camera_backend_detail = snap.backend_detail or ""
        self._camera_subtype = snap.subtype or ""
        self._camera_width = snap.width
        self._camera_height = snap.height
        self._camera_fps = snap.camera_fps
        self._camera_nominal_fps = snap.nominal_fps
        self._last_camera_error = _error_type(snap.last_camera_error)
        self._camera_unresponsive = (
            snap.status is Status.NO_CAMERA
            or snap.health_reason
            in (
                "camera_unresponsive",
                "no_frame",
            )
            or (not self._effective_armed and snap.status is Status.ERROR)
        )
        acknowledged_reason = getattr(snap, "pause_reason", None)
        acknowledged_request = getattr(snap, "pause_request", 0)
        if snap.health_reason == "camera_release_failed":
            if not self._camera_release_failed:
                self._notify(
                    "Desk Sentry 無法讓出攝影機",
                    "如果會議軟體拿不到畫面，請右鍵系統匣圖示，選「結束 Desk Sentry」。",
                    theme.app_icon(),
                    8000,
                )
            self._camera_release_failed = True
        elif self._effective_armed and snap.status is not Status.PAUSED:
            self._camera_release_failed = False
        if self._camera_release_failed:
            self._pause_ack_reason = None
            self.window.set_pause_reason(self._pause_reason, acknowledged=False)
        if (
            snap.status is Status.PAUSED
            and not self._camera_release_failed
            and acknowledged_reason is not None
            and acknowledged_reason == self._pause_reason
            and acknowledged_request == self._pause_request
        ):
            self._pause_ack_reason = acknowledged_reason
            self.window.set_pause_reason(acknowledged_reason, acknowledged=True)
            self._render_tray(settings, Status.PAUSED)
        meeting_pause_needed = (
            self._meeting_active
            and settings.auto_yield_camera
            and backend in ("exclusive", "yielded")
        )
        if backend_changed and ((self._pause_reason == "meeting") != meeting_pause_needed):
            self._apply_monitoring()
            settings = self.window.settings
        else:
            self._refresh_camera_presentation()
        if snap.status is Status.NOTICE and not settings.discreet:
            snap = replace(snap, status=Status.WATCHING)
        effective = self._effective_armed
        if snap.status is Status.PAUSED and effective:
            # A stale "paused" frame emitted just before re-arming.
            return
        if not effective and snap.status is not Status.PAUSED:
            return  # queued analysis from just before an automatic/manual pause
        now = time.monotonic()
        health_changed = snap.health_state is not self._health_state
        self._health_state = snap.health_state
        if snap.alert_started:
            self._last_alert_ts = (
                snap.alert_ts if snap.alert_ts is not None else self._wall_now().timestamp()
            )
        try:
            self._record_stats(snap)
        except Exception as error:
            # Optional counters must never prevent the privacy alert/action.
            self._log_stats_error(error)
        if settings.restore_after_alert and settings.action == "minimize_app":
            ready = self._restore_plan.update(snap.raw_status or snap.status, now)
            if ready:
                actions.restore_windows(ready)
        else:
            self._restore_plan.clear()
        if settings.restore_after_alert:
            foreground = self._foreground_plan.update(snap.raw_status or snap.status, now)
            if foreground is not None:
                actions.restore_foreground(foreground)
        else:
            self._foreground_plan.clear()
        self._latest_snapshot = snap
        away_action = self._away_plan.update(
            snap.raw_status or snap.status,
            time.monotonic(),
            action=settings.away_action,
            minutes=settings.away_minutes,
            target_apps=settings.target_apps,
            last_input_age=actions.last_input_age,
        )
        if away_action is not None:
            actions.run_action(away_action, settings.target_apps)
        display = (
            replace(
                snap, frame=None, tracks=(), self_zone=None, alert_thumbnail=None, alert_face=None
            )
            if settings.discreet
            else snap
        )
        self.window.show_snapshot(display)
        if settings.discreet:
            self.mini.hide()
            if getattr(self, "_peeking", False) and self.popup.previewing:
                # A peek is a plain preview: never the alert header and wording.
                self.popup.update_snapshot(replace(snap, status=Status.CLEAR, alert_started=False))
            else:
                self._peeking = False
                self.popup.hide()
            self.discreet_cue.update_status(snap.status)
            bubble = getattr(self, "bubble", None)
            if bubble is not None and bubble.isVisible() and not bubble.demo_running:
                bubble.set_status(self._bubble_status(snap.status))
            scenery = getattr(self, "scenery", None)
            if scenery is not None and scenery.isVisible():
                # Positions and roles only: the frame itself never leaves the engine.
                scenery.set_scene(snap.tracks, self._bubble_status(snap.status))
        else:
            self._peeking = False
        mini_shown = not settings.discreet and self.mini.isVisible()
        if mini_shown:
            self.mini.armed = settings.armed
            self.mini.set_snapshot(snap)
        preview_frame = self.popup.previewing and snap.status not in POPUP_ALERT_STATUSES
        # While the first-run tour is on screen nothing may pop up, flash or
        # beep: the camera picture has not been explained yet.
        touring = getattr(self.window, "tour_running", False) is True
        if (
            not settings.discreet
            and not touring
            and not mini_shown
            and (settings.show_mirror or preview_frame)
        ):
            self.popup.update_snapshot(snap)
        elif self.popup.isVisible() and not getattr(self, "_peeking", False):
            self.popup.hide()
        self.engine.preview_wanted = getattr(self, "_peeking", False) or (
            not settings.discreet
            and (
                mini_shown
                or self.popup.isVisible()
                or (self.window.isVisible() and not self.window.isMinimized())
            )
        )

        visit = getattr(snap, "visit_shot", None)
        if visit is not None and settings.away_guard:
            self.visits.add(
                visit.visit_id, visit.image, seated=visit.seated, taken_at=visit.taken_at
            )
        if snap.alert_thumbnail is not None:
            self.history.add(
                snap.alert_thumbnail,
                shot_id=snap.alert_shot_id,
                face=snap.alert_face,
                name=snap.alert_name,
            )
        if snap.alert_started:
            self._escalated = False
        # Only people at the "high" alert level (or unlabelled people, by default)
        # get the flash / sound / action; "medium" only turns the mirror red.
        full = snap.alert_level is Level.HIGH
        # Escalation re-flashes once per alert chain, not on every flicker.
        upgraded = (
            full
            and snap.status is Status.APPROACHING
            and self._last_status is Status.ALERT
            and not self._escalated
        )
        if upgraded:
            self._escalated = True
        if (snap.alert_started and full) or snap.level_raised or upgraded:
            color = theme.STATUS_COLOR[snap.status]
            if settings.edge_flash and not settings.discreet and not touring:
                self.flash.flash(color)
            if settings.sound and not settings.discreet and not touring:
                actions.play_alert_sound()
        near_height = (
            config.SENSITIVITY[settings.sensitivity][2] * actions.EVADE_NEAR_HEIGHT_MULTIPLIER
        )
        near = snap.evade_near or any(
            track.seen
            and (
                track.role is Role.APPROACHING
                or (track.role is Role.INTRUDER and track.box[3] - track.box[1] >= near_height)
            )
            for track in snap.tracks
        )
        raw_status = snap.raw_status or snap.status
        should_execute = self._evade_plan.update(
            raw_status,
            now,
            alert_started=snap.alert_started,
            eligible=full and near and (settings.action != "none" or bool(settings.cover_app)),
        )
        if should_execute:
            self._execute_evade(settings)
        if snap.status is not self._last_status or health_changed:
            self._last_status = snap.status
            self._render_tray(settings, snap.status)

    # ------------------------------------------------------------------ tray
    def _camera_diagnostics_text(self) -> str:
        settings = self.window.settings
        resolution = (
            f"{self._camera_width}x{self._camera_height}"
            if self._camera_width > 0 and self._camera_height > 0
            else "未知"
        )
        measured_fps = f"{self._camera_fps:.1f}" if self._camera_fps > 0 else "未知"
        nominal_fps = f"{self._camera_nominal_fps:.1f}" if self._camera_nominal_fps > 0 else "未知"
        return "\n".join(
            (
                f"版本：{self._build_info.version}",
                f"Windows 版本：{platform.version()}",
                f"執行方式：{_process_execution_mode()}",
                f"camera_mode：{settings.camera_mode}",
                f"backend：{self._camera_backend}",
                f"backend_detail：{self._camera_backend_detail or '未知'}",
                f"最後錯誤類型：{self._last_camera_error or '無'}",
                f"格式：{self._camera_subtype or '未知'}",
                f"解析度：{resolution}",
                f"fps：實測 {measured_fps}／規格 {nominal_fps}",
                f"會議中：{'是' if self._meeting_active else '否'}",
                f"auto_yield：{'是' if settings.auto_yield_camera else '否'}",
                f"低調模式：{'是' if settings.discreet else '否'}",
            )
        )

    def _refresh_camera_presentation(self) -> None:
        status_backend = (
            "manual" if self._pause_reason in ("manual", "manual_yield") else self._camera_backend
        )
        if self._pause_reason in ("locked", "schedule"):
            status_backend = self._pause_reason
        self.window.set_camera_status(
            status_backend,
            backend_detail=self._camera_backend_detail,
            subtype=self._camera_subtype,
            width=self._camera_width,
            height=self._camera_height,
            fps=self._camera_fps,
            last_error=self._last_camera_error,
            meeting_active=self._meeting_active,
            unresponsive=self._camera_unresponsive,
            release_failed=self._camera_release_failed,
            acknowledged=(
                not self._camera_release_failed
                and (
                    self._pause_reason not in ("meeting", "manual_yield")
                    or self._pause_ack_reason == self._pause_reason
                )
            ),
        )
        self.window.set_camera_diagnostics(self._camera_diagnostics_text())

    def _render_tray(self, settings: Settings, status: Status) -> None:
        degraded = self._health_state is HealthState.DEGRADED
        disguised = _disguised(settings)
        # Discreet mode keeps the recognizable app icon (a swapped icon confused
        # testers) but in its fixed colour, so the tray does not reveal alerts.
        # The disguise is the user's explicit choice to swap it for a neutral one.
        icon = (
            theme.monitor_icon()
            if disguised
            else theme.app_icon()
            if settings.discreet
            else theme.app_icon(theme.STATUS_COLOR[Status.PAUSED if degraded else status])
        )
        if self._available_update is not None:
            pixmap = icon.pixmap(32, 32)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QColor(theme.STAGE))
            painter.setBrush(QColor(theme.TEXT_2 if settings.discreet else theme.ACCENT))
            if settings.discreet:
                painter.drawEllipse(24, 1, 6, 6)
            else:
                painter.drawEllipse(21, 1, 10, 10)
            painter.end()
            icon = QIcon(pixmap)
        self.tray.setIcon(icon)
        release = self._available_update
        if hasattr(self, "_update_action"):
            self._update_action.setText(
                "有可用更新…"
                if settings.discreet
                else f"下載新版 {release.version}…"
                if release
                else ""
            )
            self._skip_update_action.setText("略過此更新" if settings.discreet else "略過此版本")
        if hasattr(self, "_quit_action"):
            self._quit_action.setText("結束" if disguised else "結束 Desk Sentry")
        if hasattr(self, "_open_action"):
            # While disguised the menu reads as a monitor's: nothing in it
            # names a camera, people or alerts.
            self._open_action.setText("開啟主視窗" if disguised else "顯示設定視窗")
            self._history_action.setVisible(not disguised)
            self._report_menu.menuAction().setVisible(not disguised)
            self._discreet_off_action.setText("切換回完整介面" if disguised else "關閉低調模式")
            if disguised:
                self._visits_action.setVisible(False)
            self._bubble_action.setVisible(self._floating_dismissed(settings))
        reason = self._pause_reason
        reason_text = {
            "locked": "已暫停 · 電腦鎖定中",
            "schedule": "已暫停 · 非監看時段",
        }.get(reason or "")
        if reason in ("meeting", "manual_yield"):
            if self._pause_ack_reason != reason:
                reason_text = "正在讓出攝影機"
            elif reason == "meeting":
                reason_text = "已暫停 · 會議中（已讓出攝影機）"
            else:
                reason_text = "已暫停 · 已讓出攝影機"
        tooltip = (
            theme.DISGUISE_NAME
            if disguised
            # Name stays visible so non-technical users can find it; status stays hidden.
            else ("Desk Sentry（低調模式・偵測中斷）" if degraded else "Desk Sentry（低調模式）")
            if settings.discreet
            else (
                f"Desk Sentry · {reason_text or theme.STATUS_TEXT[status][0]}"
                + ("（偵測中斷）" if degraded else "")
            )
        )
        self.tray.setToolTip(tooltip)
        if hasattr(self, "_pause_info"):
            self._pause_info.setText(reason_text or "")
            self._pause_info.setVisible(reason_text is not None and not disguised)
        if hasattr(self, "_yield_camera_action"):
            yielding = self._manual_yield
            self._yield_camera_action.setText("恢復使用攝影機" if yielding else "暫時讓出攝影機")
            self._yield_camera_action.setEnabled(settings.armed or yielding)
            self._yield_camera_action.setVisible(not disguised)
        if disguised:
            self._arm_action.setText("暫停更新" if settings.armed else "繼續更新")
        else:
            self._arm_action.setText("暫停監看" if settings.armed else "開始監看")
        if hasattr(self, "bubble"):
            self.bubble.paused = not settings.armed

    def _on_tray(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_current()

    # ----------------------------------------------------------- mini mirror
    def show_current(self) -> None:
        """Bring back whichever mode the user left the app in."""

        if self.window.settings.discreet:
            self.show_window()
        elif self.window.settings.compact_mode:
            self.enter_compact()
        else:
            self.show_window()

    def enter_compact(self) -> None:
        if self.window.settings.discreet:
            self.show_window()
            return
        self.window.hide()
        self.popup.hide()
        if not self.mini.isVisible():
            self.mini.restore(self.window.settings.compact_geometry)
            self.mini.show()
            self._log_ui("mini_mirror", on=True)
        self.mini.raise_()
        if not self.window.settings.compact_mode:
            self.window.update_settings(compact_mode=True)

    def exit_compact(self) -> None:
        if self.mini.isVisible():
            self._log_ui("mini_mirror", on=False)
        self.mini.hide()
        if self.window.settings.discreet:
            self.show_window()
            return
        if self.window.settings.compact_mode:
            self.window.update_settings(compact_mode=False)
        self.show_window()

    def toggle_mini(self) -> None:
        """Global hotkey: hide the mini mirror if shown, otherwise bring it up."""

        if self.window.settings.discreet:
            self.mini.hide()
            self.popup.hide()
            if self.window.isVisible():
                self.window.hide()
            else:
                self.show_window()
            return
        if self.mini.isVisible():
            self.mini.hide()
        else:
            self.enter_compact()

    def _set_hide_hotkey(self, text: str) -> bool:
        if not text:
            self.hide_hotkey.disable()
            return True
        return self.hide_hotkey.set(text)

    def _set_mark_hotkey(self, kind: str, text: str) -> bool:
        settings = self.window.settings
        others = [
            settings.mirror_hotkey,
            settings.hide_hotkey,
            settings.mark_real_hotkey if kind == "false_alarm" else settings.mark_false_hotkey,
        ]
        if text and (parse_hotkey(text) is None or any(conflicts(text, other) for other in others)):
            return False
        key = self.mark_false_hotkey if kind == "false_alarm" else self.mark_real_hotkey
        if not text:
            key.disable()
            return True
        key.install(self._app)
        return key.set(text)

    def _activate_cover(self, settings: Settings) -> actions.CoverResult:
        if not settings.cover_app:
            return actions.CoverResult()
        result = actions.bring_cover(settings.cover_app)
        reason = (
            "cover_missing" if not result.found else "cover_denied" if not result.activated else ""
        )
        if reason:
            if not hasattr(self, "_cover_failures_logged"):
                self._cover_failures_logged = set()
            key = (settings.cover_app, reason)
            if key not in self._cover_failures_logged:
                self._cover_failures_logged.add(key)
                self._log(reason)
        return result

    def _execute_evade(self, settings: Settings) -> None:
        cover = self._activate_cover(settings)
        if settings.restore_after_alert:
            self._foreground_plan.record(cover.previous)
        if settings.action == "minimize_app":
            minimized = actions.minimize_apps(settings.target_apps)
            if settings.restore_after_alert:
                self._restore_plan.record(minimized)
        elif settings.action == "curtain":
            self._show_curtain()
        elif settings.action != "none":
            actions.run_action(settings.action)

    def _restore_manual_cover(self) -> None:
        previous = self._manual_cover_previous
        self._manual_cover_previous = None
        if previous is not None:
            actions.restore_foreground(previous)

    def toggle_hidden_windows(self) -> None:
        if self.curtain.visible:
            self.curtain.hide()
            self._restore_manual_cover()
            return
        stored = self._hide_toggle.stored
        if stored or self._manual_cover_previous is not None:
            if stored:
                self._hide_toggle.toggle(self.window.settings.target_apps)
            self._restore_manual_cover()
            return
        cover = self._activate_cover(self.window.settings)
        self._manual_cover_previous = cover.previous
        if self.window.settings.hide_hotkey_style == "curtain":
            self._show_curtain()
            return
        self._hide_toggle.toggle(self.window.settings.target_apps)

    def _show_curtain(self) -> None:
        if self.curtain.visible:
            return
        self._curtain_mini_was_visible = self.mini.isVisible()
        if self.window.settings.discreet:
            self._curtain_mini_was_visible = False
            self.mini.hide()
            self.engine.preview_wanted = False
            self.curtain.set_discreet(True)
            self.curtain.show(self.window.settings.hide_hotkey)
            return
        if not self._curtain_mini_was_visible:
            self.mini.restore(self.window.settings.compact_geometry)
            self.mini.armed = self.window.settings.armed
            self.mini.set_snapshot(self._latest_snapshot)
            self.mini.show()
        self.engine.preview_wanted = True
        self.curtain.show(self.window.settings.hide_hotkey)

    def _curtain_hidden(self) -> None:
        if not self._curtain_mini_was_visible:
            self.mini.hide()
        self._restore_manual_cover()

    def open_history(self, anchor: object) -> None:
        if self._history_window is None:
            self._history_window = HistoryWindow(
                self.history, stats=self.stats, discreet=self.window.settings.discreet
            )
            self._history_window.on_label = self.label_person
        self._history_window.open_near(anchor if isinstance(anchor, QWidget) else None)

    def label_person(self, item: HistoryItem) -> None:
        if item.face is None:
            return
        dialog = LabelDialog(
            thumbnail_image(item.thumbnail),
            [p.name for p in self.people.people],
            item.name,
            level_of=lambda name: found.level if (found := self.people.find_name(name)) else None,
        )
        if not dialog.exec():
            return
        try:
            person = self.people.label(dialog.result_name, dialog.result_level, item.face)
        except ValueError:
            return
        item.name = person.name
        self._people_changed()
        self.window.refresh_people()

    def _people_changed(self) -> None:
        self.people.save()
        self.engine.set_people(self.people.snapshot())

    def _history_changed(self) -> None:
        self.mini.history_count = len(self.history)
        self.mini.view.set_unseen(self.history.unseen)
        self.window.set_unseen(self.history.unseen)

    def _mini_to_tray(self) -> None:
        self.mini.hide()
        self._hidden_to_tray()

    def _hidden_to_tray(self) -> None:
        self._log_ui("window_hidden")
        if not self._hint_shown:
            self._hint_shown = True
            self._notify(
                "Desk Sentry 仍在背景監看",
                (
                    "有人從身後靠近時會彈出後照鏡。右鍵系統匣圖示可暫停或結束。"
                    if self.window.settings.show_mirror
                    else "Desk Sentry 仍在背景監看。右鍵系統匣圖示可暫停或結束。"
                ),
                theme.app_icon(),
                4000,
            )

    def _mirror_screen(self) -> QScreen | None:
        reference = self.window.settings.mirror_screen
        if reference is None:
            return None  # MirrorPopup follows the current primary screen.
        entries = self.discreet_cue.catalog.entries()
        target = resolve_mirror_screen(reference, entries)
        if target is None:
            target = next((entry for entry in entries if entry.primary), None)
        return cast(QScreen, target.screen) if target is not None else None

    def _preview_mirror(self) -> None:
        if not self.window.settings.discreet:
            self.popup.preview(self._latest_snapshot)

    def _disable_popup(self) -> None:
        self.window.update_settings(show_mirror=False)
        self._log("popup_disabled")
        self._notify("已關閉後照鏡", "可在 設定 › 提醒 重新開啟。", theme.app_icon(), 4000)

    def _apply_popup(self, settings: Settings) -> None:
        self.popup.corner = settings.mirror_corner
        self.popup.mirror_width = settings.mirror_width
        if settings.mirror_onboarded and not settings.show_mirror and self.popup.previewing:
            self.popup.hide()

    def show_window(self) -> None:
        if not self.window.isVisible():
            self._log_ui("window_shown", disguise=_disguised(self.window.settings))
        if _disguised(self.window.settings) and not self.window.isVisible():
            # Reopened from the tray or the bubble, possibly with someone
            # watching: start on 系統狀態, not on the page left open last time.
            self.window.show_page("overview")
        self.window.show()
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()
        self._follow_window()
        settings = self.window.settings
        # First time the window is opened: walk a new user through it. Never in
        # discreet mode, where explaining the camera on screen defeats the point.
        if not settings.tour_done and not settings.discreet:
            self._log_ui("tour_started")
            self.window.start_tour()

    def shutdown_now(self) -> None:
        """Finish persistent state before Windows can terminate this process."""
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self._quitting = True
        self.engine.stop()
        # Engine.stop already flushes its active logger. A disabled logger may
        # still hold app-side records, so it must also be flushed in that case.
        if self.engine.diagnostics is not self._diagnostics:
            self._diagnostics.flush()
        try:
            config.save(self.window.settings, self._path)
        except OSError as error:
            logging.getLogger(__name__).info("Cannot save settings at shutdown: %s", error)

    def quit(self) -> None:
        self._quitting = True
        if hasattr(self, "_update_timer"):
            self._update_timer.stop()
        self.discreet_cue.close()
        if hasattr(self, "bubble"):
            self.bubble.close()
        if hasattr(self, "scenery"):
            self.scenery.close()
        self._schedule_timer.stop()
        self._schedule_resync_timer.stop()
        self._session_notifications.close()
        self.curtain.hide()
        self.hotkey.close()
        self.hide_hotkey.close()
        self.mark_false_hotkey.close()
        self.mark_real_hotkey.close()
        self.history.clear()
        self.window.allow_close = True
        self.tray.hide()
        self._app.quit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="desk-sentry")
    parser.add_argument("--minimized", action="store_true", help="start in the system tray")
    parser.add_argument(
        "--quit", action="store_true", help="ask the running instance to exit cleanly"
    )
    parser.add_argument("--settings", type=Path, default=None, help="settings JSON path")
    parser.add_argument(
        "--smoke-test", action="store_true", help="load the model and exit without opening a camera"
    )
    args = parser.parse_args(argv)

    if args.quit:
        # No model, settings, mutex acquisition or new application instance for a quit request.
        core = QCoreApplication.instance() or QCoreApplication(["desk-sentry", "--quit"])
        _signal_running_instance(b"quit")
        del core
        return 0

    if args.smoke_test:
        import numpy as np

        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        PersonDetector(model_path()).detect(blank)
        models = model_path().parent
        if not FaceEmbedder.available(models):
            print("face models missing", file=sys.stderr)
            return 3
        FaceEmbedder(models).embed(blank, Box(100, 50, 400, 470))
        print("smoke test ok")
        return 0

    app = QApplication(sys.argv if argv is None else ["desk-sentry", *argv])
    app.setApplicationName("Desk Sentry")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(theme.STYLESHEET)
    app.setWindowIcon(theme.app_icon())

    if _signal_running_instance():
        return 0
    mutex = SingleInstanceMutex()
    if not mutex.acquire():
        # The first process may still be loading its model before opening its IPC server.
        for _ in range(10):
            if _signal_running_instance():
                break
            time.sleep(0.1)
        return 0
    if not model_path().is_file():
        QMessageBox.critical(
            None,
            "Desk Sentry",
            f"找不到偵測模型：\n{model_path()}\n\n請重新解壓完整的 DeskSentry 資料夾，"
            "或在原始碼目錄執行 tools/fetch_model.py。",
        )
        mutex.close()
        return 2

    try:
        _configure_logging()
        _install_crash_logging()
        logging.getLogger(__name__).info(
            "start version=%s mode=%s settings=%s minimized=%s",
            __version__,
            _execution_mode(),
            "custom" if args.settings else "default",
            args.minimized,
        )
        instance = DeskSentryApp(
            app,
            args.settings or config.default_path(),
            start_hidden=args.minimized,
        )
        server = _listen_for_other_instances(instance)
        shutdown = EndSessionFilter(
            int(instance.window.winId()), instance.quit, shutdown_now=instance.shutdown_now
        )
        app.installNativeEventFilter(shutdown)
        try:
            return app.exec()
        finally:
            app.removeNativeEventFilter(shutdown)
            server.close()
    finally:
        mutex.close()


def _install_crash_logging() -> None:
    """Write uncaught exceptions to app.log, from Qt slots and from threads.

    The app runs under pythonw, which has no console: without this an
    exception in a slot, or one that ends a thread, left no trace at all. The
    trace is the diagnostics form (no source lines, no absolute paths).
    """

    logger = logging.getLogger("desk_sentry")
    previous_hook = sys.excepthook
    previous_thread_hook = threading.excepthook

    def log_uncaught(kind: str, error: BaseException | None) -> None:
        if isinstance(error, Exception):
            logger.error("Uncaught exception in %s:\n%s", kind, _diagnostic_trace(error))
        elif error is not None:
            logger.error("Uncaught %s in %s", type(error).__name__, kind)

    def excepthook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        log_uncaught("main thread", exc)
        with contextlib.suppress(Exception):  # pythonw: stderr may be None
            previous_hook(exc_type, exc, tb)

    def thread_excepthook(args: threading.ExceptHookArgs) -> None:
        name = args.thread.name if args.thread is not None else "?"
        log_uncaught(f"thread {name}", args.exc_value)
        with contextlib.suppress(Exception):
            previous_thread_hook(args)

    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook


def _configure_logging() -> None:
    logger = logging.getLogger("desk_sentry")
    if any(isinstance(handler, RotatingFileHandler) for handler in logger.handlers):
        return
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "DeskSentry"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            folder / "app.log", maxBytes=1024 * 1024, backupCount=1, encoding="utf-8"
        )
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def _signal_running_instance(command: bytes = b"show") -> bool:
    """Ask an already running Desk Sentry to show its window. True if one answered."""

    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_NAME)
    if not socket.waitForConnected(300):
        return False
    socket.write(command + b"\n")
    socket.waitForBytesWritten(300)
    # Keep the named pipe alive until the server consumes the command. In
    # particular, a short-lived --quit client must not discard its unread write.
    socket.waitForReadyRead(700)
    socket.disconnectFromServer()
    return True


def _listen_for_other_instances(instance: DeskSentryApp) -> QLocalServer:
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(INSTANCE_NAME)  # stale name after a crash
    if not server.listen(INSTANCE_NAME):
        raise RuntimeError("Cannot listen for another DeskSentry instance")
    connections: set[QLocalSocket] = set()

    def on_connection() -> None:
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if connection is None:
                continue
            connections.add(connection)
            connection.disconnected.connect(
                lambda connection=connection: connections.discard(connection)
            )
            connection.disconnected.connect(connection.deleteLater)

            def read_command(connection: QLocalSocket = connection) -> None:
                if connection.bytesAvailable() < 4:
                    return
                command = bytes(connection.readAll().data()).strip()
                connection.write(b"ok\n")
                connection.waitForBytesWritten(100)
                if command == b"quit":
                    instance.quit()
                elif command == b"show":
                    instance.show_current()
                connection.disconnectFromServer()

            connection.readyRead.connect(read_command)
            read_command()

    server.newConnection.connect(on_connection)
    return server


if __name__ == "__main__":
    raise SystemExit(main())
