"""Polish round 18: contrast, label tracking, template punctuation, row alignment."""

from __future__ import annotations

import re

import pytest
from PySide6.QtWidgets import QFrame, QLabel

from desk_sentry.config import Settings
from desk_sentry.ui import theme
from desk_sentry.ui.main_window import MainWindow


def _luminance(colour: str) -> float:
    channels = [int(colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("text", [theme.TEXT, theme.TEXT_2, theme.TEXT_3])
@pytest.mark.parametrize("ground", [theme.BG, theme.SURFACE])
def test_every_text_colour_is_readable_on_the_window_grounds(text: str, ground: str) -> None:
    assert _contrast(text, ground) >= 4.5  # WCAG AA for 12-13 px text


def test_tertiary_text_is_still_quieter_than_secondary() -> None:
    assert _luminance(theme.TEXT_3) < _luminance(theme.TEXT_2)


def test_section_titles_are_not_letter_spaced() -> None:
    rule = re.search(r"#sectionTitle \{([^}]*)\}", theme.STYLESHEET)
    assert rule is not None and "letter-spacing" not in rule.group(1)


def test_disabled_buttons_look_disabled() -> None:
    assert "QPushButton:disabled" in theme.STYLESHEET


def _window(qtbot) -> MainWindow:
    window = MainWindow(Settings(), lambda _settings: None)
    qtbot.addWidget(window)
    return window


def _advanced(qtbot) -> MainWindow:
    """Main window with 進階設定 expanded and laid out (it is collapsed by default)."""
    window = _window(qtbot)
    window.resize(1180, 2000)
    window.show()
    window.expand_all_settings_groups()
    qtbot.wait(50)
    return window


def test_info_row_and_visits_banner_use_no_middle_dots(qtbot) -> None:
    window = _window(qtbot)
    window.set_unseen_visits(3)
    assert "·" not in window._info_hint.full_text
    assert "·" not in window.visits_banner.text()
    assert "3 次有人靠近" in window.visits_banner.text()


def test_stacked_dependent_marker_is_level_with_its_title(qtbot) -> None:
    window = _advanced(qtbot)
    row = window.schedule_days_row  # 星期: title over a row of day toggles
    title = next(label for label in row.findChildren(QLabel) if label.text() == "星期")
    marker = row.findChild(QFrame, "dependentMarker")
    assert marker is not None
    title_centre = title.mapTo(row, title.rect().center()).y()
    marker_centre = marker.mapTo(row, marker.rect().center()).y()
    assert abs(title_centre - marker_centre) <= 3


def test_hotkey_hints_sit_under_their_titles(qtbot) -> None:
    window = _advanced(qtbot)
    for hint in (window.hide_hotkey_hint, *window._mark_hotkey_hints.values()):
        assert hint.x() < window.hide_hotkey.x()  # left column, not under the editor


def test_log_folder_row_has_a_title(qtbot) -> None:
    window = _window(qtbot)
    titles = [
        label.text()
        for label in window.open_diagnostics_row.findChildren(QLabel)
        if label.objectName() == "settingTitle"
    ]
    assert titles == ["記錄資料夾"]


# ------------------------------------------------- finish-review follow-ups
def test_button_hover_is_a_visible_step_from_rest() -> None:
    assert theme.BUTTON_HOVER != theme.RAISED_HOVER
    assert f"QPushButton:hover {{ background: {theme.BUTTON_HOVER}; }}" in theme.STYLESHEET


def test_disabled_buttons_keep_a_button_outline_on_any_surface() -> None:
    rule = re.search(r"QPushButton:disabled \{([^}]*)\}", theme.STYLESHEET)
    assert rule is not None
    assert "background: transparent" in rule.group(1) and "border: 1px solid" in rule.group(1)


def test_history_count_chip_is_not_stretched_to_the_button_row(qtbot) -> None:
    from desk_sentry.ui.history import AlertHistory, HistoryWindow

    window = HistoryWindow(AlertHistory())
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(20)
    assert window._count_chip.height() < window.clear_button.height()


def test_seat_hint_sits_at_the_right_edge(qtbot) -> None:
    from PySide6.QtCore import Qt

    window = _window(qtbot)
    assert window._info_hint.alignment() & Qt.AlignmentFlag.AlignRight


def test_buttons_styled_on_their_own_do_not_pick_up_the_disabled_outline(qtbot) -> None:
    # The global QPushButton:disabled rule draws a 1 px outline; a button whose own
    # sheet leaves `border` unset (icon, segment, stepper buttons) would inherit it.
    from PySide6.QtWidgets import QPushButton

    window = _advanced(qtbot)
    offenders = []
    for button in window.findChildren(QPushButton):
        base = re.search(r"QPushButton\s*\{([^}]*)\}", button.styleSheet())
        # `border:` itself; `border-radius` does not set the outline.
        if base is not None and not re.search(r"(?<![-\w])border\s*:", base.group(1)):
            offenders.append(button.accessibleName() or button.text() or repr(button))
    assert offenders == []
