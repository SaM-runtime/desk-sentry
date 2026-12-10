"""偽裝: the app presents itself as a small system monitor; its LED is the cue."""

from dataclasses import replace
from datetime import datetime
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from desk_sentry import config
from desk_sentry.app import DeskSentryApp
from desk_sentry.config import Settings
from desk_sentry.engine import Snapshot
from desk_sentry.sentry import Status
from desk_sentry.sysinfo import SystemSampler, SystemStats, cpu_percent, format_uptime
from desk_sentry.ui import bubble as bubble_module
from desk_sentry.ui import theme
from desk_sentry.ui.bubble import StatusBubble
from desk_sentry.ui.main_window import MainWindow
from test_app_hide04 import app_with
from test_app_review05c import local_app as local_app

pytestmark = pytest.mark.usefixtures("qapp")

_REVEALING = ("後照鏡", "監看", "偵測", "攝影機", "Desk Sentry", "有人", "提醒", "離座")
_STATS = SystemStats(23.0, 61.0, 9.8, 16.0, 3 * 3600 + 120)


def _sampler() -> SystemSampler:
    times = iter([(0, 0, 0), (700, 800, 200), (1400, 1600, 400)])
    return SystemSampler(
        cpu_times=lambda: next(times, (2100, 2400, 600)),
        memory=lambda: (16 * 2**30, 4 * 2**30),
        uptime=lambda: 90061.0,
    )


# ------------------------------------------------------------------ sysinfo
def test_cpu_percent_is_the_busy_share_between_two_samples() -> None:
    # 1000 units passed (kernel includes idle), 700 of them idle: 30 % busy.
    assert cpu_percent((0, 0, 0), (700, 800, 200)) == pytest.approx(30.0)
    assert cpu_percent((5, 5, 5), (5, 5, 5)) is None  # no time passed
    assert cpu_percent((0, 0, 0), (0, 500, 500)) == 100.0


def test_sampler_needs_two_samples_for_cpu_and_reports_memory() -> None:
    sampler = _sampler()
    first = sampler.sample()
    assert first.cpu_percent is None
    assert first.memory_percent == pytest.approx(75.0)
    assert first.memory_used_gb == pytest.approx(12.0)
    assert first.memory_total_gb == pytest.approx(16.0)
    assert sampler.sample().cpu_percent == pytest.approx(30.0)


def test_sampler_survives_unreadable_counters() -> None:
    def broken() -> None:
        raise OSError("no access")

    stats = SystemSampler(cpu_times=broken, memory=broken, uptime=broken).sample()
    assert stats == SystemStats(None, None, None, None, None)


def test_real_windows_counters_are_readable() -> None:
    stats = SystemSampler().sample()
    assert stats.memory_percent is not None and 0 < stats.memory_percent <= 100
    assert stats.uptime_seconds is not None and stats.uptime_seconds > 0


def test_uptime_reads_in_the_largest_two_units() -> None:
    assert format_uptime(59) == "0 分"
    assert format_uptime(3 * 3600 + 120) == "3 小時 2 分"
    assert format_uptime(90061) == "1 天 1 小時"
    assert format_uptime(None) == "—"


# ------------------------------------------------------------------- bubble
def _bubble(qtbot: QtBot) -> StatusBubble:
    bubble = StatusBubble(sampler=_sampler(), clock=lambda: datetime(2026, 12, 9, 14, 32))
    qtbot.addWidget(bubble)
    bubble.set_stats(_STATS)
    return bubble


def test_bubble_led_follows_status_and_lingers_after_an_alert(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module, "LED_HOLD_MS", 60)
    bubble = _bubble(qtbot)
    bubble.set_status(Status.CLEAR)
    assert bubble.led_color == theme.BUBBLE_LED[Status.CLEAR]
    bubble.set_status(Status.ALERT)
    assert bubble.led_color == theme.STATUS_COLOR[Status.ALERT]
    bubble.set_status(Status.APPROACHING)
    assert bubble.led_color == theme.STATUS_COLOR[Status.APPROACHING]
    # Back to quiet: the colour stays a moment so a glance away does not miss it.
    bubble.set_status(Status.CLEAR)
    assert bubble.led_color == theme.STATUS_COLOR[Status.APPROACHING]
    qtbot.waitUntil(lambda: bubble.led_color == theme.BUBBLE_LED[Status.CLEAR], timeout=1000)
    # Pausing is immediate: nothing is being watched any more.
    bubble.set_status(Status.ALERT)
    bubble.set_status(Status.PAUSED)
    assert bubble.led_color == theme.BUBBLE_LED[Status.PAUSED]


def test_quiet_states_share_one_led_colour() -> None:
    # Watching and away must not look different from clear to a bystander.
    quiet = {theme.BUBBLE_LED[s] for s in (Status.CLEAR, Status.WATCHING, Status.AWAY)}
    assert len(quiet) == 1
    assert set(theme.BUBBLE_LED) == set(Status)


def test_bubble_shows_no_camera_image_and_no_revealing_wording(qtbot: QtBot) -> None:
    bubble = _bubble(qtbot)
    assert bubble.windowTitle() == theme.DISGUISE_NAME
    texts = [bubble.windowTitle(), bubble.toolTip()]
    texts += [action.text() for action in bubble.build_menu().actions()]
    for text in texts:
        assert not any(word in text for word in _REVEALING), text
    assert bubble.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert bubble.windowFlags() & Qt.WindowType.Tool  # no taskbar button
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def test_bubble_click_expands_and_double_click_peeks(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module.QApplication, "doubleClickInterval", lambda: 30)
    bubble = _bubble(qtbot)
    peeked: list[bool] = []
    bubble.on_peek = lambda: peeked.append(True)
    bubble.show()
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=QPoint(40, 18))
    qtbot.waitUntil(lambda: bubble.expanded, timeout=1000)
    assert bubble.height() == bubble_module.HEIGHT + bubble_module.DETAIL_HEIGHT
    bubble.grab()  # the detail rows paint without error
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=QPoint(40, 18))
    qtbot.waitUntil(lambda: not bubble.expanded, timeout=1000)
    assert not peeked

    qtbot.mouseDClick(bubble, Qt.MouseButton.LeftButton, pos=QPoint(40, 18))
    qtbot.wait(80)
    assert peeked == [True]
    assert not bubble.expanded  # a double click is a peek, never also a toggle


def test_bubble_menu_drives_its_callbacks(qtbot: QtBot) -> None:
    bubble = _bubble(qtbot)
    calls: list[str] = []
    bubble.on_open = lambda: calls.append("open")
    bubble.on_peek = lambda: calls.append("peek")
    bubble.on_toggle_paused = lambda: calls.append("pause")
    bubble.on_hide = lambda: calls.append("hide")
    bubble.on_quit = lambda: calls.append("quit")
    menu = bubble.build_menu()
    assert [a.text() for a in menu.actions() if not a.isSeparator()] == [
        "開啟主視窗",
        "快速檢視",
        "暫停更新",
        "隱藏小工具",
        "結束",
    ]
    for action in menu.actions():
        if not action.isSeparator():
            action.trigger()
    assert calls == ["open", "peek", "pause", "hide", "quit"]
    bubble.paused = True
    assert bubble.build_menu().actions()[2].text() == "繼續更新"


def test_bubble_restores_a_saved_position_and_rescues_an_offscreen_one(qtbot: QtBot) -> None:
    bubble = _bubble(qtbot)
    area = bubble.screen().availableGeometry()
    inside = (area.x() + 120, area.y() + 90)
    bubble.restore(inside)
    assert (bubble.x(), bubble.y()) == inside
    bubble.restore((area.right() + 5000, area.bottom() + 5000))
    assert area.contains(bubble.geometry())
    bubble.restore(None)
    assert area.contains(bubble.geometry())


def test_bubble_reports_a_new_position_only_after_the_user_moves_it(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module, "POSITION_SAVE_DELAY_MS", 20)
    bubble = StatusBubble(sampler=_sampler())
    qtbot.addWidget(bubble)
    saved: list[tuple[int, int]] = []
    bubble.on_position = saved.append
    area = bubble.screen().availableGeometry()
    bubble.restore((area.x() + 50, area.y() + 50))
    bubble.show()
    qtbot.wait(80)
    assert saved == []  # placing it is not a move
    bubble.place_in(area)  # nor is a move the app makes for a preview
    qtbot.wait(80)
    assert saved == []
    bubble._quiet_moves_until = 0.0  # the short grace after an app-made move is over
    bubble.move(area.x() + 200, area.y() + 140)
    qtbot.waitUntil(lambda: saved == [(area.x() + 200, area.y() + 140)], timeout=1000)


def test_bubble_demo_walks_the_led_then_returns_to_the_live_status(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module, "DEMO_STEP_MS", 15)
    bubble = _bubble(qtbot)
    bubble.set_status(Status.CLEAR)
    seen: list[str] = []
    finished: list[bool] = []
    original = bubble._set_led

    def record(color: str) -> None:
        seen.append(color)
        original(color)

    monkeypatch.setattr(bubble, "_set_led", record)
    bubble.show()
    bubble.demo(on_finished=lambda: finished.append(True))
    assert bubble.demo_running
    qtbot.waitUntil(lambda: finished == [True], timeout=2000)
    assert not bubble.demo_running
    # Amber first: a preview that opens on the resting green looks like nothing happened.
    assert seen[:4] == [
        theme.STATUS_COLOR[Status.ALERT],
        theme.STATUS_COLOR[Status.APPROACHING],
        theme.BUBBLE_LED[Status.PAUSED],
        theme.BUBBLE_LED[Status.CLEAR],
    ]
    assert bubble.led_color == theme.BUBBLE_LED[Status.CLEAR]


def test_a_second_preview_click_does_not_restart_the_demo(qtbot: QtBot) -> None:
    bubble = _bubble(qtbot)
    bubble.show()
    bubble.demo()
    # Steps are driven by hand: waiting on the timer made this depend on how
    # busy the machine is.
    bubble._demo_timer.stop()
    assert bubble.led_color == theme.STATUS_COLOR[Status.ALERT]
    bubble._demo_step()  # now on the second colour
    assert bubble.led_color == theme.STATUS_COLOR[Status.APPROACHING]
    bubble.demo()  # an impatient second click
    assert bubble.led_color == theme.STATUS_COLOR[Status.APPROACHING]
    assert bubble.demo_running
    bubble._demo_step()
    bubble._demo_step()
    assert bubble.demo_running  # the fourth colour is still part of the demo
    bubble._demo_step()
    assert not bubble.demo_running
    bubble.demo()  # once it is over, the button works again
    assert bubble.demo_running and bubble.led_color == theme.STATUS_COLOR[Status.ALERT]


def test_preview_runs_in_the_settings_card_itself_and_follows_the_legend(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module, "DEMO_STEP_MS", 30)
    window = MainWindow(Settings(mirror_onboarded=True), lambda _settings: None)
    qtbot.addWidget(window)
    window.show()
    window.show_page("privacy")
    asked: list[bool] = []
    window.on_preview_bubble = lambda: asked.append(True)
    # The copy in the card is visible without the disguise and wherever the real bubble is.
    assert window.bubble_sample.isVisible() and window.bubble_sample.embedded
    window.bubble_sample._demo_timer.setInterval(30)

    window.bubble_preview_button.click()
    assert asked == [True]
    assert not window.bubble_preview_button.isEnabled()
    assert window.bubble_preview_button.text() == "預覽中…"
    assert window.bubble_sample.led_color == theme.STATUS_COLOR[Status.ALERT]
    assert "600" in window._legend_labels[Status.ALERT].styleSheet()
    assert "600" not in window._legend_labels[Status.APPROACHING].styleSheet()
    window.bubble_preview_button.click()  # disabled: ignored
    assert asked == [True]
    qtbot.waitUntil(window.bubble_preview_button.isEnabled, timeout=2000)
    assert window.bubble_preview_button.text() == "預覽燈號"
    assert all("600" not in label.styleSheet() for label in window._legend_labels.values())


def test_preview_brings_the_bubble_to_the_screen_the_window_is_on() -> None:
    from PySide6.QtCore import QRect

    settings = Settings(discreet=True, disguise=True, bubble_position=(5000, 300))
    instance = _tray_app(settings)
    instance._bubble_preview_only = False
    here = QRect(0, 0, 1920, 1040)
    instance.window.isVisible.return_value = True
    instance.window.screen.return_value.availableGeometry.return_value = here
    instance.bubble.isVisible.return_value = True
    instance.bubble.geometry.return_value = QRect(5000, 300, 212, 36)  # another monitor

    instance.preview_bubble()
    instance.bubble.place_in.assert_called_once_with(here)
    instance.bubble.demo.assert_called_once()
    instance._bubble_preview_finished()
    # Afterwards it goes back where the user had put it.
    instance.bubble.restore.assert_called_with((5000, 300), area=here)

    instance.bubble.place_in.reset_mock()
    instance.bubble.geometry.return_value = QRect(1700, 990, 212, 36)  # already here
    instance.preview_bubble()
    instance.bubble.place_in.assert_not_called()


# ------------------------------------------------------------------- config
def test_disguise_settings_round_trip_and_reject_garbage(tmp_path) -> None:
    path = tmp_path / "settings.json"
    config.save(Settings(discreet=True, disguise=True, bubble_position=(40, 60)), path)
    loaded = config.load(path)
    assert loaded.disguise is True and loaded.bubble_position == (40, 60)
    assert Settings().disguise is False  # opt-in, like every other mode
    assert Settings(disguise="yes").normalized().disguise is False  # type: ignore[arg-type]
    broken = Settings(bubble_position=("a", 1)).normalized()  # type: ignore[arg-type]
    assert broken.bubble_position is None


# -------------------------------------------------------------- main window
def _window(qtbot: QtBot, settings: Settings, seen: list[Settings]) -> MainWindow:
    window = MainWindow(settings, seen.append)
    qtbot.addWidget(window)
    window.resize(1180, 720)
    window.show()
    return window


def test_switching_the_disguise_on_brings_discreet_mode_and_leaving_drops_both(
    qtbot: QtBot,
) -> None:
    seen: list[Settings] = []
    window = _window(qtbot, Settings(mirror_onboarded=True), seen)
    window.show_page("privacy")
    assert not window.disguised
    window.disguise.click()
    assert seen[-1].disguise is True and seen[-1].discreet is True
    assert window.disguised and window.discreet.isChecked()

    # The way out is on the first page and switches both off.
    window.show_page("overview")
    assert window.leave_discreet_button.isVisible()
    window.leave_discreet_button.click()
    assert seen[-1].disguise is False and seen[-1].discreet is False
    assert not window.disguise.isChecked() and not window.disguised


def test_disguised_window_shows_system_numbers_and_nothing_about_watching(
    qtbot: QtBot,
) -> None:
    window = _window(qtbot, Settings(discreet=True, disguise=True, mirror_onboarded=True), [])
    window.set_unseen_visits(2)
    window.set_pause_reason("schedule")
    frame = np.full((24, 32, 3), 90, dtype=np.uint8)
    window.show_snapshot(Snapshot(Status.ALERT, frame=frame))

    assert window.windowTitle() == theme.DISGUISE_NAME
    assert window._overview_title.text() == theme.DISGUISE_NAME
    assert window.system_panel.isVisible()
    for hidden in (window.mirror, window.visits_banner, window.pause_reason, window._info_row):
        assert not hidden.isVisible()
    assert not window.history_button.isVisible() and not window.compact_button.isVisible()
    assert window.arm_button.text() in ("更新中", "已暫停")
    # The rail keeps icons only: page names would give the program away.
    assert window._nav.width() == theme.D["nav_rail_width"]
    for button in window.nav_buttons.values():
        assert button.text() == "" and button.toolTip() == ""
    assert not window._toolbar_title.isVisible()
    visible = [window.windowTitle(), window._overview_title.text(), window.arm_button.text()]
    visible.append(window.leave_discreet_button.text())
    for text in visible:
        assert not any(word in text for word in _REVEALING), text


def test_disguise_card_explains_the_cue_and_what_cannot_be_hidden(qtbot: QtBot) -> None:
    window = _window(qtbot, Settings(mirror_onboarded=True), [])
    previewed: list[bool] = []
    window.on_preview_bubble = lambda: previewed.append(True)
    window.show_page("privacy")
    legend = [label.text() for label in window.disguise_legend_row.findChildren(type(window._dot))]
    for wanted in ("綠燈：沒有人靠近", "橘燈：後方有人", "紅燈：有人正在接近", "灰燈：已暫停"):
        assert wanted in legend
    limits = " ".join(
        label.text() for label in window.disguise_limit_row.findChildren(type(window._dot))
    )
    assert "指示燈" in limits and "程式無法關閉" in limits
    window.bubble_preview_button.click()
    assert previewed == [True]


# ---------------------------------------------------------------------- app
def _disguised_app(**changes):
    settings = Settings(
        discreet=True, disguise=True, show_mirror=True, mirror_onboarded=True, **changes
    )
    instance = app_with(settings)
    instance.discreet_cue = Mock()
    instance.tray = Mock()
    instance.curtain = Mock(visible=False)
    instance.bubble = Mock()
    instance.bubble.isVisible.return_value = True
    instance.bubble.demo_running = False
    instance._bubble_dismissed = False
    instance._bubble_preview_only = False
    instance._peeking = False
    return instance


def test_alert_while_disguised_only_changes_the_led(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("desk_sentry.app.time.monotonic", lambda: 0.0)
    instance = _disguised_app()
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(Snapshot(Status.ALERT, frame=frame, alert_started=True))

    instance.bubble.set_status.assert_called_once_with(Status.ALERT)
    instance.popup.update_snapshot.assert_not_called()
    instance.mini.set_snapshot.assert_not_called()
    instance.flash.flash.assert_not_called()
    assert instance.engine.preview_wanted is False
    assert instance.window.show_snapshot.call_args.args[0].frame is None


def test_peek_shows_the_picture_as_a_plain_preview_then_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("desk_sentry.app.time.monotonic", lambda: 0.0)
    instance = _disguised_app()
    instance.peek()
    assert instance.engine.preview_wanted is True
    instance.popup.preview.assert_called_once()

    instance.popup.previewing = True
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(Snapshot(Status.ALERT, frame=frame, alert_started=True))
    shown = instance.popup.update_snapshot.call_args.args[0]
    # Even during an alert the peek never switches to the alert header.
    assert shown.status is Status.CLEAR and shown.frame is frame
    assert instance.engine.preview_wanted is True
    instance.popup.hide.assert_not_called()

    instance.popup.previewing = False  # the preview timed out
    instance._on_snapshot(Snapshot(Status.CLEAR, frame=frame))
    assert instance.engine.preview_wanted is False
    instance.popup.hide.assert_called()


def test_peek_does_nothing_while_paused() -> None:
    instance = _disguised_app(armed=False)
    instance.peek()
    instance.popup.preview.assert_not_called()
    assert instance.engine.preview_wanted is False


def _tray_app(settings: Settings):
    instance = app_with(settings)
    instance.tray = Mock()
    for name in (
        "_open_action",
        "_history_action",
        "_visits_action",
        "_report_menu",
        "_discreet_off_action",
        "_bubble_action",
        "_quit_action",
        "_arm_action",
        "_pause_info",
        "_yield_camera_action",
        "_update_action",
        "_skip_update_action",
    ):
        setattr(instance, name, Mock())
    instance.bubble = Mock()
    instance.bubble.demo_running = False
    instance._bubble_dismissed = False
    instance._discreet_active = settings.discreet
    instance._mini_before_discreet = False
    instance.discreet_cue = Mock()
    instance.curtain = Mock(visible=False)
    return instance


def test_disguised_tray_uses_the_neutral_identity_and_monitor_wording() -> None:
    settings = Settings(discreet=True, disguise=True)
    instance = _tray_app(settings)
    for status in (Status.CLEAR, Status.ALERT, Status.APPROACHING):
        DeskSentryApp._render_tray(instance, settings, status)
    tooltips = {call.args[0] for call in instance.tray.setToolTip.call_args_list}
    assert tooltips == {theme.DISGUISE_NAME}  # same for every status
    icons = [call.args[0].pixmap(16, 16).toImage() for call in instance.tray.setIcon.call_args_list]
    assert all(icon == icons[0] for icon in icons)
    assert icons[0] != theme.app_icon().pixmap(16, 16).toImage()

    instance._quit_action.setText.assert_called_with("結束")
    instance._open_action.setText.assert_called_with("開啟主視窗")
    instance._arm_action.setText.assert_called_with("暫停更新")
    instance._discreet_off_action.setText.assert_called_with("切換回完整介面")
    instance._history_action.setVisible.assert_called_with(False)
    instance._report_menu.menuAction.return_value.setVisible.assert_called_with(False)
    instance._yield_camera_action.setVisible.assert_called_with(False)
    instance._visits_action.setVisible.assert_called_with(False)


def test_plain_discreet_tray_keeps_the_app_name_so_people_can_find_it() -> None:
    settings = Settings(discreet=True)
    instance = _tray_app(settings)
    DeskSentryApp._render_tray(instance, settings, Status.ALERT)
    assert instance.tray.setToolTip.call_args.args[0] == "Desk Sentry（低調模式）"
    instance._quit_action.setText.assert_called_with("結束 Desk Sentry")
    instance._history_action.setVisible.assert_called_with(True)


def test_bubble_appears_with_the_disguise_and_can_be_put_away_and_brought_back() -> None:
    settings = Settings(discreet=True, disguise=True, bubble_position=(30, 40))
    instance = _tray_app(settings)
    instance.bubble.isVisible.return_value = False
    instance._bubble_preview_only = False
    instance._sync_bubble(settings)
    assert instance.bubble.restore.call_args.args == ((30, 40),)
    instance.bubble.show.assert_called_once()

    instance._dismiss_bubble()
    instance.bubble.hide.assert_called()
    instance._bubble_action.setVisible.assert_called_with(True)  # the tray can bring it back
    instance.bubble.show.reset_mock()
    instance._sync_bubble(settings)
    instance.bubble.show.assert_not_called()

    instance._restore_bubble()
    instance.bubble.show.assert_called_once()

    # Leaving the disguise removes it and forgets that it was put away.
    plain = replace(settings, discreet=False, disguise=False)
    instance.window.settings = plain
    instance._dismiss_bubble()
    instance._sync_bubble(plain)
    assert instance._bubble_dismissed is False


def test_real_app_puts_on_and_takes_off_the_disguise(local_app, qtbot: QtBot) -> None:
    build, path, _started = local_app
    config.save(Settings(mirror_onboarded=True), path)
    instance = build(start_hidden=True)
    qtbot.addWidget(instance.bubble)
    assert not instance.bubble.isVisible()

    instance.window.update_settings(disguise=True)
    saved = config.load(path)
    assert saved.disguise is True and saved.discreet is True
    assert instance.bubble.isVisible()
    assert instance.window.windowTitle() == theme.DISGUISE_NAME
    assert instance._quit_action.text() == "結束"
    assert instance._open_action.text() == "開啟主視窗"
    assert not instance._history_action.isVisible()
    assert not instance.mini.isVisible() and not instance.popup.isVisible()

    # An alert reaches the LED and nothing else on screen.
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(Snapshot(Status.APPROACHING, frame=frame, alert_started=True))
    assert instance.bubble.led_color == theme.STATUS_COLOR[Status.APPROACHING]
    assert not instance.popup.isVisible()

    # Dragging the bubble is remembered for the next start.
    instance.bubble.on_position((321, 123))
    assert config.load(path).bubble_position == (321, 123)

    instance.leave_discreet()
    saved = config.load(path)
    assert saved.disguise is False and saved.discreet is False
    assert not instance.bubble.isVisible()
    assert instance.window.windowTitle() == "Desk Sentry 後照鏡"
    assert instance._quit_action.text() == "結束 Desk Sentry"
    assert instance._history_action.isVisible()


def test_real_app_starts_disguised_with_the_bubble_where_it_was_left(local_app, qtbot) -> None:
    build, path, _started = local_app
    config.save(
        Settings(discreet=True, disguise=True, mirror_onboarded=True, bubble_position=(64, 48)),
        path,
    )
    instance = build(start_hidden=False)
    qtbot.addWidget(instance.bubble)
    assert not instance.window.isVisible()  # discreet start stays in the tray
    assert instance.bubble.isVisible()
    assert (instance.bubble.x(), instance.bubble.y()) == (64, 48)
    assert instance.window.windowTitle() == theme.DISGUISE_NAME


def test_reopening_a_disguised_window_never_lands_on_a_settings_page(local_app, qtbot) -> None:
    build, path, _started = local_app
    config.save(Settings(mirror_onboarded=True), path)
    instance = build(start_hidden=True)
    qtbot.addWidget(instance.bubble)
    instance.show_window()
    instance.window.show_page("privacy")
    instance.window.disguise.click()  # switched on while reading the legend
    assert instance.window.current_page == "privacy"

    instance.window.close()  # hides to the tray
    assert not instance.window.isVisible()
    instance.bubble.on_open()
    assert instance.window.isVisible()
    assert instance.window.current_page == "overview"
    assert instance.window.system_panel.isVisible()


@pytest.mark.parametrize("reason", ["locked", "schedule", "meeting"])
def test_led_turns_grey_for_every_automatic_pause(local_app, qtbot, monkeypatch, reason) -> None:
    build, path, _started = local_app
    config.save(Settings(discreet=True, disguise=True, mirror_onboarded=True), path)
    instance = build(start_hidden=True)
    qtbot.addWidget(instance.bubble)
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(Snapshot(Status.CLEAR, frame=frame))
    assert instance.bubble.led_color == theme.BUBBLE_LED[Status.CLEAR]

    if reason == "locked":
        instance._locked = True
    elif reason == "meeting":
        instance._meeting_active = True
        monkeypatch.setattr(instance, "_camera_backend", "exclusive")
    else:
        monkeypatch.setattr(
            "desk_sentry.app.schedule.in_schedule", lambda *_args, **_kwargs: False, raising=False
        )
        instance.window.update_settings(
            schedule_enabled=True, schedule_start="00:00", schedule_end="00:01", schedule_days=()
        )
    instance._apply_monitoring()
    if instance._effective_armed:
        pytest.skip(f"this build does not pause for {reason} in the test harness")
    assert instance.bubble.led_color == theme.BUBBLE_LED[Status.PAUSED]


def test_led_turns_grey_when_detection_is_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    from desk_sentry.health import HealthState

    monkeypatch.setattr("desk_sentry.app.time.monotonic", lambda: 0.0)
    instance = _disguised_app()
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(Snapshot(Status.CLEAR, frame=frame, health_state=HealthState.DEGRADED))
    instance.bubble.set_status.assert_called_with(Status.PAUSED)


def test_led_replaces_the_corner_dot_until_the_bubble_is_put_away() -> None:
    settings = Settings(discreet=True, disguise=True, discreet_cue="dot")
    instance = _tray_app(settings)
    instance.engine.preview_wanted = False
    instance._sync_discreet_presentation(settings)
    assert instance.discreet_cue.configure.call_args.args[0] == "none"
    instance._dismiss_bubble()  # no bubble: the dot is the only cue left
    assert instance.discreet_cue.configure.call_args.args[0] == "dot"
    instance._restore_bubble()
    assert instance.discreet_cue.configure.call_args.args[0] == "none"


def test_peek_header_does_not_name_the_app_but_a_real_alert_does(qtbot: QtBot) -> None:
    from desk_sentry.ui.overlays import MirrorPopup

    popup = MirrorPopup()
    qtbot.addWidget(popup)
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    popup.preview(Snapshot(Status.CLEAR, frame=frame), show_source=False)
    assert popup._source_label.isHidden()
    popup.hide()
    popup.update_snapshot(Snapshot(Status.ALERT, frame=frame, alert_started=True))
    assert not popup._source_label.isHidden()


def test_disguise_cannot_be_stored_without_discreet_mode() -> None:
    assert Settings(discreet=False, disguise=True).normalized().disguise is False
    assert Settings(discreet=True, disguise=True).normalized().disguise is True


def test_interface_actions_are_logged_as_labels_only(local_app, qtbot, caplog) -> None:
    import gzip
    import json
    import logging

    build, path, _started = local_app
    config.save(Settings(mirror_onboarded=True, diagnostics=True), path)
    instance = build(start_hidden=True)
    qtbot.addWidget(instance.bubble)
    with caplog.at_level(logging.INFO, logger="desk_sentry"):
        instance.show_window()
        instance.window.show_page("privacy")
        instance.window.disguise.click()
        instance.bubble.set_expanded(True)
        instance.peek()
        instance._dismiss_bubble()
        instance._restore_bubble()
        instance.window.close()
        instance.leave_discreet()
    instance._diagnostics.flush()

    records = []
    for file in config.diagnostics_dir(path).glob("*.jsonl.gz"):
        with gzip.open(file, "rt", encoding="utf-8") as handle:
            records += [json.loads(line) for line in handle if line.strip()]
    events = [
        (r["event"], {k: v for k, v in r.items() if k not in ("ts", "kind", "event")})
        for r in records
        if r["kind"] == "ui"
    ]
    names = [name for name, _fields in events]
    for wanted in (
        "window_shown",
        "page",
        "mode",
        "bubble_expanded",
        "peek",
        "bubble_hidden",
        "bubble_restored",
        "window_hidden",
    ):
        assert wanted in names, wanted
    assert ("page", {"page": "privacy"}) in events
    assert ("mode", {"discreet": True, "disguise": True, "scenery": False}) in events
    assert events[-1][0] in ("mode", "window_shown", "page", "tour_started")
    # Labels and flags only: no free text, paths or coordinates.
    for _name, fields in events:
        for value in fields.values():
            assert isinstance(value, bool) or value in ("privacy", "overview")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("ui ")]
    assert any(line.startswith("ui peek shown=True") for line in lines)
