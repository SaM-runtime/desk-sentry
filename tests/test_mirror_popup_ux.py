"""Task 17 rear-view popup privacy and onboarding contracts."""

from __future__ import annotations

import json
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QEnterEvent, QGuiApplication
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from desk_sentry import config
from desk_sentry.config import Settings, load
from desk_sentry.engine import Snapshot
from desk_sentry.sentry import Status
from desk_sentry.ui import motion, theme
from desk_sentry.ui.main_window import MainWindow
from desk_sentry.ui.overlays import MirrorPopup
from test_app_review05c import local_app as local_app


def _alert(*, started: bool = True) -> Snapshot:
    return Snapshot(
        Status.ALERT,
        frame=np.zeros((90, 160, 3), dtype=np.uint8),
        alert_started=started,
    )


def test_new_install_defaults_to_mirror_off_and_not_onboarded(tmp_path) -> None:
    loaded = load(tmp_path / "missing-settings.json")

    assert loaded.show_mirror is False
    assert loaded.mirror_onboarded is False


@pytest.mark.parametrize("show_mirror", [True, False])
def test_existing_mirror_choice_is_preserved_and_counts_as_onboarded(
    tmp_path, show_mirror: bool
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"show_mirror": show_mirror}), encoding="utf-8")

    loaded = load(path)

    assert loaded.show_mirror is show_mirror
    assert loaded.mirror_onboarded is True


def test_popup_dismissal_suppresses_new_alerts_until_ninety_seconds(qtbot: QtBot) -> None:
    now = [10.0]
    popup = MirrorPopup(clock=lambda: now[0])
    qtbot.addWidget(popup)
    popup.update_snapshot(_alert())
    qtbot.mouseClick(popup, Qt.MouseButton.LeftButton)

    now[0] += 89
    popup.update_snapshot(_alert())
    assert not popup.isVisible()

    now[0] += 1
    popup.update_snapshot(_alert())
    assert popup.isVisible()


def test_popup_without_dismissal_still_shows_each_alert_and_lingers(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    popup = MirrorPopup()
    qtbot.addWidget(popup)

    popup.update_snapshot(_alert())
    assert popup.isVisible()
    popup.update_snapshot(Snapshot(Status.CLEAR))
    assert popup.isVisible()
    qtbot.waitUntil(popup.isHidden, timeout=3500)

    popup.update_snapshot(_alert())
    assert popup.isVisible()


def test_disable_popup_button_updates_real_app_logs_and_notifies(local_app) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=True, mirror_onboarded=True, diagnostics=True), path)
    instance = build()
    instance.popup.update_snapshot(_alert())
    assert instance.popup.isVisible()

    instance.popup._disable_button.click()

    assert instance.window.settings.show_mirror is False
    assert instance.window.show_mirror.isChecked() is False
    assert instance.popup.isHidden()
    records = [json.loads(line) for line in instance._diagnostics._buffer]
    assert [record for record in records if record["kind"] == "popup_disabled"]
    title, text = instance.tray.messages[-1]
    assert title == "已關閉後照鏡"
    assert text == "可在 設定 › 提醒 重新開啟。"


def test_declining_onboarding_immediately_ends_preview_and_stops_frame_forwarding(
    local_app,
) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=False, mirror_onboarded=False), path)
    instance = build(start_hidden=False)
    instance.window.mirror_onboarding_preview_button.click()
    assert instance.popup.isVisible() and instance.popup.previewing

    instance.window.mirror_onboarding_decline_button.click()

    assert instance.popup.isHidden()
    assert instance.popup.previewing is False
    instance.popup.update_snapshot = Mock(wraps=instance.popup.update_snapshot)
    instance._on_snapshot(Snapshot(Status.CLEAR, frame=np.ones((90, 160, 3), dtype=np.uint8)))
    instance.popup.update_snapshot.assert_not_called()


def test_turning_off_regular_switch_immediately_ends_preview(local_app) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=True, mirror_onboarded=True, tour_done=True), path)
    instance = build(start_hidden=False)
    instance.window.mirror_preview_button.click()
    assert instance.popup.isVisible() and instance.popup.previewing

    instance.window.show_mirror.click()

    assert instance.window.settings.show_mirror is False
    assert instance.popup.isHidden()
    assert instance.popup.previewing is False


def test_hover_actions_keep_small_popup_inside_bottom_right_corner(qtbot, monkeypatch):
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    popup = MirrorPopup()
    qtbot.addWidget(popup)
    popup.setStyleSheet(theme.STYLESHEET)
    popup.mirror_width = 240
    popup.corner = "bottom-right"
    popup.update_snapshot(Snapshot(Status.APPROACHING, alert_started=True))
    point = QPointF(10, 10)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()

    assert popup._disable_button.isVisible()
    assert popup._close_button.isVisible()
    area = QGuiApplication.primaryScreen().availableGeometry()
    assert popup.geometry().bottomRight() == area.bottomRight()


def test_preview_uses_selected_corner_expires_without_dismissal_side_effects(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    dismissed: list[None] = []
    popup = MirrorPopup()
    qtbot.addWidget(popup)
    popup.corner = "bottom-left"
    popup.on_dismissed = lambda: dismissed.append(None)

    popup.preview(_alert())

    screen = QGuiApplication.primaryScreen()
    assert screen is not None
    area = screen.availableGeometry()
    assert popup.geometry().left() == area.left()
    assert popup.geometry().bottom() == area.bottom()
    assert popup.previewing is True
    assert popup._hide_timer.interval() == 2500
    assert popup._dismissed is False
    assert popup._dismissed_until == 0.0
    qtbot.mouseClick(popup, Qt.MouseButton.LeftButton)
    assert popup.isHidden()
    assert popup.previewing is False
    assert popup._dismissed is False
    assert popup._dismissed_until == 0.0
    assert dismissed == []

    popup.preview(_alert())
    qtbot.waitUntil(popup.isHidden, timeout=3200)
    assert popup.previewing is False
    assert popup._dismissed is False
    assert popup._dismissed_until == 0.0
    assert dismissed == []


def test_real_alert_ends_preview_without_clearing_dismissal_cooldown(qtbot: QtBot) -> None:
    now = [0.0]
    dismissed: list[None] = []
    popup = MirrorPopup(clock=lambda: now[0])
    popup.on_dismissed = lambda: dismissed.append(None)
    qtbot.addWidget(popup)
    popup.update_snapshot(_alert())
    qtbot.mouseClick(popup, Qt.MouseButton.LeftButton)
    assert popup._dismissed_until == 90.0

    now[0] = 10.0
    popup.preview(_alert())
    assert popup.isVisible() and popup.previewing
    popup.update_snapshot(_alert())
    assert popup.isHidden()
    assert popup.previewing is False
    assert popup._dismissed_until == 90.0
    assert dismissed == [None]

    now[0] = 89.0
    popup.update_snapshot(_alert())
    assert popup.isHidden()
    now[0] = 90.0
    popup.update_snapshot(_alert())
    assert popup.isVisible()


def test_continued_alert_takes_over_preview_without_resetting_dismissal_cooldown(
    qtbot: QtBot,
) -> None:
    now = [0.0]
    popup = MirrorPopup(clock=lambda: now[0])
    qtbot.addWidget(popup)
    popup.update_snapshot(_alert())
    qtbot.mouseClick(popup, Qt.MouseButton.LeftButton)
    assert popup._dismissed_until == 90.0

    now[0] = 10.0
    popup.preview(_alert())
    popup.update_snapshot(
        Snapshot(
            Status.APPROACHING,
            frame=np.zeros((90, 160, 3), dtype=np.uint8),
            alert_started=False,
            continued=True,
        )
    )

    assert popup.previewing is False
    assert popup.isHidden()
    assert popup._dismissed is True
    assert popup._dismissed_until == 90.0


def test_continued_alert_replaces_enabled_settings_preview_with_normal_popup(local_app) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=True, mirror_onboarded=True, tour_done=True), path)
    instance = build(start_hidden=False)
    instance.window.mirror_preview_button.click()
    assert instance.popup.previewing

    instance._on_snapshot(
        Snapshot(
            Status.APPROACHING,
            frame=np.zeros((90, 160, 3), dtype=np.uint8),
            alert_started=False,
            continued=True,
        )
    )

    assert instance.popup.isVisible()
    assert instance.popup.previewing is False
    assert instance.popup._title.text() == "有人正在接近"


def test_continued_alert_closes_disabled_onboarding_preview_without_showing_live_frame(
    local_app,
) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=False, mirror_onboarded=False), path)
    instance = build(start_hidden=False)
    instance.window.mirror_onboarding_preview_button.click()
    assert instance.popup.previewing

    instance._on_snapshot(
        Snapshot(
            Status.ALERT,
            frame=np.ones((90, 160, 3), dtype=np.uint8),
            alert_started=False,
            continued=True,
        )
    )

    assert instance.window.settings.show_mirror is False
    assert instance.popup.previewing is False
    assert instance.popup.isHidden()


def test_disabled_onboarding_preview_tracks_frames_and_yields_to_real_alert(local_app) -> None:
    build, path, _started = local_app
    config.save(
        Settings(
            show_mirror=False,
            mirror_onboarded=False,
            mirror_corner="bottom-left",
            tour_done=True,  # the first-run tour would hold the pop-up back
        ),
        path,
    )
    instance = build(start_hidden=False)
    assert instance.window.mirror_onboarding_card.isVisible()

    instance.window.mirror_onboarding_preview_button.click()
    assert instance.popup.isVisible() and instance.popup.previewing
    assert instance.popup.corner == "bottom-left"
    ordinary = Snapshot(
        Status.CLEAR,
        frame=np.full((90, 160, 3), 80, dtype=np.uint8),
    )
    instance._on_snapshot(ordinary)
    assert instance.popup.isVisible() and instance.popup.previewing
    assert instance.popup._view._snapshot.frame is ordinary.frame

    instance._on_snapshot(_alert())
    assert instance.popup.isHidden()
    assert instance.popup.previewing is False


def test_onboarding_choice_persists_and_does_not_return_after_restart(local_app) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=False, mirror_onboarded=False), path)
    first = build(start_hidden=False)
    assert first.window.mirror_onboarding_card.isVisible()

    first.window.mirror_onboarding_decline_button.click()

    persisted = config.load(path)
    assert persisted.show_mirror is False
    assert persisted.mirror_onboarded is True
    second = build(start_hidden=False)
    assert second.window.settings.mirror_onboarded is True
    assert not second.window.mirror_onboarding_card.isVisible()


@pytest.mark.parametrize(
    ("button_name", "expected_mirror"),
    [
        ("mirror_onboarding_enable_button", True),
        ("mirror_onboarding_decline_button", False),
    ],
)
def test_first_show_onboarding_records_choice(
    qtbot: QtBot, button_name: str, expected_mirror: bool
) -> None:
    saved: list[Settings] = []
    window = MainWindow(
        Settings(show_mirror=False, mirror_onboarded=False),
        saved.append,
        list_cameras=list,
    )
    qtbot.addWidget(window)
    window.resize(1200, 800)
    assert window.mirror_onboarding_card.isHidden()

    window.show()
    qtbot.waitUntil(window.mirror_onboarding_card.isVisible)
    qtbot.mouseClick(getattr(window, button_name), Qt.MouseButton.LeftButton)

    assert window.settings.show_mirror is expected_mirror
    assert window.settings.mirror_onboarded is True
    assert window.mirror_onboarding_card.isHidden()
    assert saved[-1].show_mirror is expected_mirror
    assert saved[-1].mirror_onboarded is True


def test_programmatic_mirror_choices_keep_switch_knob_in_sync(local_app, qtbot: QtBot) -> None:
    build, path, _started = local_app
    config.save(Settings(show_mirror=False, mirror_onboarded=False), path)
    instance = build(start_hidden=False)

    instance.window.mirror_onboarding_enable_button.click()

    switch = instance.window.show_mirror
    assert switch.isChecked() is True
    qtbot.waitUntil(lambda: switch._position == 1.0)

    instance.popup.update_snapshot(_alert())
    instance.popup._disable_button.click()

    assert switch.isChecked() is False
    qtbot.waitUntil(lambda: switch._position == 0.0)


def test_regular_switch_choice_completes_onboarding(qtbot: QtBot) -> None:
    saved: list[Settings] = []
    window = MainWindow(
        Settings(show_mirror=False, mirror_onboarded=False),
        saved.append,
        list_cameras=list,
    )
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(window.mirror_onboarding_card.isVisible)

    window.show_mirror.click()

    assert window.settings.show_mirror is True
    assert window.settings.mirror_onboarded is True
    assert window.mirror_onboarding_card.isHidden()
    assert saved[-1].mirror_onboarded is True


def test_discreet_first_show_does_not_show_or_complete_onboarding(qtbot: QtBot) -> None:
    saved: list[Settings] = []
    window = MainWindow(
        Settings(discreet=True, mirror_onboarded=False),
        saved.append,
        list_cameras=list,
    )
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()

    assert not window.mirror_onboarding_card.isVisible()
    assert window.settings.mirror_onboarded is False
    assert all(not settings.mirror_onboarded for settings in saved)
