"""Wheel gestures scroll settings without editing focused or dynamic controls."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QKeySequenceEdit,
    QSlider,
    QSpinBox,
    QTimeEdit,
)

from desk_sentry.camera_shared import CameraInfo
from desk_sentry.config import Settings
from desk_sentry.ui.controls import SegmentedControl
from desk_sentry.ui.main_window import MainWindow


@pytest.mark.parametrize("kind", ["combo", "spin", "segments", "time", "hotkey", "slider"])
@pytest.mark.parametrize("focused", [False, True])
def test_wheel_over_setting_scrolls_page_without_changing_value(qtbot, kind, focused):
    window = MainWindow(Settings(), lambda _settings: None)
    qtbot.addWidget(window)
    window.resize(1180, 420)
    window.show()
    window.show_page("detection")
    scroll = window.settings_scroll()
    content = window.page_root()
    column = content.layout().itemAt(0).widget()
    if kind == "combo":
        control = QComboBox()
        control.addItems(["One", "Two", "Three"])
        control.setCurrentIndex(1)
        value = control.currentIndex
    elif kind == "spin":
        control = QSpinBox()
        control.setValue(50)
        value = control.value
    elif kind == "segments":
        control = SegmentedControl([("one", "One"), ("two", "Two")], "one")
        value = control.currentIndex
    elif kind == "time":
        control = QTimeEdit()
        value = control.time
    elif kind == "hotkey":
        control = QKeySequenceEdit()
        value = control.keySequence
    else:
        control = QSlider(Qt.Orientation.Horizontal)
        control.setValue(50)
        value = control.value
    column.layout().insertWidget(0, control)  # added after the settings page was built
    QApplication.processEvents()
    scroll.verticalScrollBar().setValue(100)
    control.setFocus() if focused else content.setFocus()
    before = value()
    position = scroll.verticalScrollBar().value()
    local = control.rect().center()
    event = QWheelEvent(
        QPointF(local),
        QPointF(control.mapToGlobal(local)),
        QPoint(),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(control, event)
    assert value() == before
    assert scroll.verticalScrollBar().value() > position


def test_show_focuses_page_root_but_tab_and_arrows_still_edit(qtbot):
    window = MainWindow(
        Settings(),
        lambda _settings: None,
        list_cameras=lambda: [CameraInfo(0, "Built in"), CameraInfo(1, "USB")],
    )
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    assert window.focusWidget() is window.page_root("overview")
    window.show_page("detection")
    content = window.page_root()
    window.sensitivity.buttons[0].setFocus()
    window.hide()
    window.show()
    QApplication.processEvents()
    assert window.focusWidget() is content
    window.resize(700, 640)  # the rail folds to icons; the page keeps its focus
    QApplication.processEvents()
    assert window.focusWidget() is content
    qtbot.keyClick(content, Qt.Key.Key_Tab)
    assert window.focusWidget() is not content
    qtbot.waitUntil(window.camera.isEnabled)
    window.camera.setFocus(Qt.FocusReason.TabFocusReason)
    before = window.camera.currentIndex()
    qtbot.keyClick(window.camera, Qt.Key.Key_Down)
    assert window.camera.currentIndex() == before + 1
    assert window.settings.camera_name == "USB"
