"""Usability fixes from tester feedback: fewer visible settings, findable exits."""

from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint
from pytestqt.qtbot import QtBot

from desk_sentry.config import Settings
from desk_sentry.ui.main_window import MainWindow
from test_app_hide04 import app_with

pytestmark = pytest.mark.usefixtures("qapp")


def _window(qtbot: QtBot, settings: Settings, seen: list[Settings]) -> MainWindow:
    window = MainWindow(settings, seen.append)
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    return window


_GROUPS = [
    "低調模式",
    "偵測細節",
    "你自己",
    "閃避",
    "離座時自動動作",
    "認得的人",
    "快捷鍵",
    "系統",
    "監看時段",
]


def test_advanced_settings_start_folded_and_open_one_group_per_click(qtbot: QtBot) -> None:
    window = _window(qtbot, Settings(), [])
    # Everyday choices are on screen without expanding anything.
    for control in (window.sensitivity, window.show_mirror, window.away_guard, window.camera):
        assert control.isVisibleTo(window)
    # Rarely used ones wait in folded groups, whose names and contents stay listed.
    for control in (window.discreet, window.action, window.hide_hotkey, window.schedule_enabled):
        assert not control.isVisibleTo(window)
    assert list(window.settings_groups) == _GROUPS
    for group in window.settings_groups.values():
        assert group.header.isVisibleTo(window) and group.summary.text()
        assert not group.expanded

    shortcuts = window.settings_groups["快捷鍵"]
    shortcuts.header.click()
    assert shortcuts.expanded and window.hide_hotkey.isVisibleTo(window)
    assert not window.discreet.isVisibleTo(window)  # only the clicked group opens
    shortcuts.header.click()
    assert not shortcuts.expanded and not window.hide_hotkey.isVisibleTo(window)


def test_folded_settings_page_is_a_fraction_of_the_open_one(qtbot: QtBot) -> None:
    window = _window(qtbot, Settings(), [])
    content = window._settings_content
    folded = content.sizeHint().height()
    window.expand_all_settings_groups()
    opened = content.sizeHint().height()
    assert folded < opened * 0.6


def test_every_privacy_switch_starts_off() -> None:
    s = Settings()
    assert not s.away_guard
    assert not s.away_guard_save
    assert not s.away_guard_when_locked
    assert not s.diagnostics
    assert not s.update_check_enabled


def test_away_guard_options_appear_only_once_the_guard_is_on(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    window = _window(qtbot, Settings(), seen)
    rows = (window.away_guard_save_row, window.away_guard_locked_row)
    assert not window.away_guard.isChecked()
    assert all(not row.isVisibleTo(window) for row in rows)
    assert not window.away_guard_keep_row.isVisibleTo(window)

    window.away_guard.click()
    assert seen[-1].away_guard is True
    assert all(row.isVisibleTo(window) for row in rows)
    assert not window.away_guard_save.isChecked()  # saving is still opt-in
    assert not window.away_guard_keep_row.isVisibleTo(window)

    window.away_guard_save.click()
    assert seen[-1].away_guard_save is True
    assert window.away_guard_keep_row.isVisibleTo(window)
    window.away_guard_keep_days.setCurrentIndex(window.away_guard_keep_days.findData("30"))
    assert seen[-1].away_guard_keep_days == 30
    assert "加密存在本機" in window.privacy_label.text()  # the footer never overstates privacy


def test_watching_while_locked_is_its_own_switch(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    window = _window(qtbot, Settings(away_guard=True), seen)
    assert window.pause_when_locked_notice.isHidden()

    window.away_guard_when_locked.click()
    assert seen[-1].away_guard_when_locked is True
    assert not window.pause_when_locked_notice.isHidden()
    assert window.pause_when_locked_row.graphicsEffect() is not None  # shown as not applicable


def test_unseen_visits_show_a_banner_that_opens_the_photos(qtbot: QtBot) -> None:
    window = _window(qtbot, Settings(away_guard=True), [])
    opened = []
    window.on_open_visits = lambda: opened.append(True)
    assert not window.visits_banner.isVisible()

    window.set_unseen_visits(2)
    assert window.visits_banner.isVisible()
    assert "2 次有人靠近" in window.visits_banner.text()
    assert window.open_visits_button.text() == "查看離座紀錄（2 則新）"
    window.visits_banner.click()
    assert opened == [True]

    window.set_unseen_visits(0)
    assert not window.visits_banner.isVisible()


def test_discreet_stage_has_a_visible_way_back(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    window = _window(qtbot, Settings(discreet=True), seen)
    assert window.leave_discreet_button.isVisible()
    window.leave_discreet_button.click()
    assert seen[-1].discreet is False
    assert not window.leave_discreet_button.isVisible()


def test_tray_can_leave_discreet_mode_without_finding_the_setting() -> None:
    app = app_with(Settings(discreet=True))
    app.show_current = Mock()
    app.leave_discreet()
    app.window.update_settings.assert_called_once_with(discreet=False)
    app.show_current.assert_called_once()


def test_only_the_locked_switch_keeps_the_guard_watching_while_locked() -> None:
    from test_app_automation05 import EngineRecorder, TimerRecorder

    cases = (((False, False), "locked"), ((True, False), "locked"), ((True, True), None))
    for (guard, when_locked), expected in cases:
        app = app_with(
            Settings(pause_when_locked=True, away_guard=guard, away_guard_when_locked=when_locked)
        )
        app.engine = EngineRecorder()
        app._schedule_timer = TimerRecorder()
        app._render_tray = Mock()
        app._refresh_camera_presentation = Mock()
        app.discreet_cue = Mock()
        app._locked = True
        app._apply_monitoring()
        assert app._pause_reason == expected


def _header_y(window: MainWindow, title: str) -> int:
    viewport = window._settings_scroll.viewport()
    return window.settings_groups[title].header.mapTo(viewport, QPoint(0, 0)).y()


def test_a_group_taller_than_the_drawer_opens_with_its_header_at_the_top(
    qtbot: QtBot,
) -> None:
    window = _window(qtbot, Settings(), [])
    # Narrow window at its minimum height: the drawer cannot fit an open 快捷鍵.
    window.resize(760, 300)
    qtbot.wait(50)
    if window._narrow:
        window.open_drawer()
        qtbot.wait(400)
    window._settings_scroll.verticalScrollBar().setValue(0)
    group = window.settings_groups["快捷鍵"]
    group.header.click()
    qtbot.wait(50)
    assert group.height() > window._settings_scroll.viewport().height()  # the case under test
    # Not centred (ensureWidgetVisible's choice for tall widgets): header first.
    qtbot.waitUntil(lambda: 0 <= _header_y(window, "快捷鍵") <= 24, timeout=2000)


def test_a_group_that_fits_is_shown_whole(qtbot: QtBot) -> None:
    window = _window(qtbot, Settings(), [])
    window.resize(1200, 640)
    qtbot.wait(50)
    viewport = window._settings_scroll.viewport()
    window._settings_scroll.verticalScrollBar().setValue(0)
    group = window.settings_groups["監看時段"]  # the last group, below the fold
    group.header.click()

    def whole() -> bool:
        top = _header_y(window, "監看時段")
        return top >= 0 and top + group.height() <= viewport.height()

    qtbot.waitUntil(whole, timeout=2000)
