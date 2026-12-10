"""The floating widgets follow the main window to the screen the user dragged it to."""

from unittest.mock import Mock

import pytest
from PySide6.QtCore import QRect
from pytestqt.qtbot import QtBot

from desk_sentry import config
from desk_sentry.config import Settings
from desk_sentry.ui import bubble as bubble_module
from desk_sentry.ui.bubble import StatusBubble
from desk_sentry.ui.main_window import MainWindow
from test_app_hide04 import app_with

pytestmark = pytest.mark.usefixtures("qapp")

LEFT = QRect(-1920, 138, 1920, 1032)  # a second monitor to the left of the primary


def _bubble(qtbot: QtBot) -> StatusBubble:
    bubble = StatusBubble()
    qtbot.addWidget(bubble)
    return bubble


def test_bubble_keeps_its_corner_and_margin_when_it_follows_to_another_screen(
    qtbot: QtBot,
) -> None:
    bubble = _bubble(qtbot)
    here = bubble.screen().availableGeometry()
    # Parked 4 px from the right edge and 6 px from the bottom of this screen.
    bubble.move(here.right() - bubble.width() - 3, here.bottom() - bubble.height() - 5)
    position = bubble.follow(LEFT)
    assert position is not None
    moved = QRect(position[0], position[1], bubble.width(), bubble.height())
    assert LEFT.contains(moved)
    assert LEFT.right() - moved.right() == 4 and LEFT.bottom() - moved.bottom() == 6
    assert (bubble.x(), bubble.y()) == position

    # Top-left stays top-left.
    bubble.move(here.x() + 10, here.y() + 20)
    position = bubble.follow(LEFT)
    assert position == (LEFT.x() + 10, LEFT.y() + 20)


def test_follow_does_nothing_on_the_same_screen_and_never_leaves_a_smaller_one(
    qtbot: QtBot,
) -> None:
    bubble = _bubble(qtbot)
    here = bubble.screen().availableGeometry()
    bubble.move(here.x() + 300, here.y() + 200)
    assert bubble.follow(here) is None
    assert (bubble.x(), bubble.y()) == (here.x() + 300, here.y() + 200)

    small = QRect(5000, 0, 320, 240)
    position = bubble.follow(small)
    assert position is not None
    assert small.contains(QRect(position[0], position[1], bubble.width(), bubble.height()))


def test_following_is_not_saved_as_a_drag_by_the_widget_itself(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bubble_module, "POSITION_SAVE_DELAY_MS", 20)
    bubble = _bubble(qtbot)
    saved: list[tuple[int, int]] = []
    bubble.on_position = saved.append
    bubble.show()
    bubble.follow(LEFT)
    qtbot.wait(80)
    assert saved == []  # the app stores the returned position once, explicitly


def _app(settings: Settings):
    instance = app_with(settings)
    instance.bubble = Mock()
    instance.scenery = Mock()
    instance.window.isVisible.return_value = True
    instance.window.screen.return_value.availableGeometry.return_value = LEFT
    return instance


def test_app_moves_visible_widgets_to_the_windows_screen_and_remembers_it() -> None:
    instance = _app(Settings(discreet=True, disguise=True, scenery=True))
    instance.bubble.isVisible.return_value = True
    instance.bubble.follow.return_value = (-300, 1100)
    instance.scenery.isVisible.return_value = True
    instance.scenery.follow.return_value = None  # already there

    instance._follow_window()

    instance.bubble.follow.assert_called_once_with(LEFT)
    instance.scenery.follow.assert_called_once_with(LEFT)
    instance.window.update_settings.assert_called_once_with(bubble_position=(-300, 1100))


def test_app_leaves_hidden_widgets_and_a_hidden_window_alone() -> None:
    instance = _app(Settings(discreet=True, disguise=True))
    instance.bubble.isVisible.return_value = False
    instance.scenery.isVisible.return_value = False
    instance._follow_window()
    instance.bubble.follow.assert_not_called()

    instance.bubble.isVisible.return_value = True
    instance.window.isVisible.return_value = False  # in the tray: nowhere to follow to
    instance._follow_window()
    instance.bubble.follow.assert_not_called()
    instance.window.update_settings.assert_not_called()


def test_opening_the_window_also_brings_the_widgets_over() -> None:
    instance = _app(Settings(discreet=True, disguise=True))
    instance.bubble.isVisible.return_value = True
    instance.bubble.follow.return_value = (-300, 1100)
    instance.scenery.isVisible.return_value = False
    instance.show_window()
    instance.bubble.follow.assert_called_once_with(LEFT)


def test_main_window_remembers_where_the_user_left_it(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    moved: list[bool] = []
    window = MainWindow(Settings(), seen.append)
    qtbot.addWidget(window)
    window.on_user_moved = lambda: moved.append(True)
    window.show()
    area = window.screen().availableGeometry()
    window.setGeometry(area.x() + 40, area.y() + 60, 900, 600)
    assert seen == []  # a move made by code is not remembered

    window._user_moved()  # what the end of a real drag triggers
    assert seen[-1].window_geometry == (area.x() + 40, area.y() + 60, 900, 600)
    assert moved == [True]
    window._user_moved()
    assert len(seen) == 1  # unchanged: nothing to save again


def test_main_window_reopens_there_unless_that_screen_is_gone(qtbot: QtBot, tmp_path) -> None:
    probe = MainWindow(Settings(), lambda _settings: None)
    qtbot.addWidget(probe)
    area = probe.screen().availableGeometry()
    saved = (area.x() + 80, area.y() + 70, 880, 560)

    path = tmp_path / "settings.json"
    config.save(Settings(window_geometry=saved), path)
    window = MainWindow(config.load(path), lambda _settings: None)
    qtbot.addWidget(window)
    assert (window.x(), window.y(), window.width(), window.height()) == saved

    gone = MainWindow(Settings(window_geometry=(90_000, 90_000, 880, 560)), lambda _s: None)
    qtbot.addWidget(gone)
    assert area.intersects(gone.geometry()) or gone.pos().x() < 90_000  # default placement

    assert Settings(window_geometry=(0, 0, 10, 10)).normalized().window_geometry is None
    assert Settings(window_geometry=("a", 0, 900, 600)).normalized().window_geometry is None  # type: ignore[arg-type]
