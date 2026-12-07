"""Review round 17: gaps a user runs into without ever seeing an error."""

from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from desk_sentry.app import DeskSentryApp
from desk_sentry.config import Settings
from desk_sentry.engine import VISIT_PHOTO_MAX_SIZE, Snapshot
from desk_sentry.sentry import Status
from desk_sentry.ui import theme
from desk_sentry.ui import visits as visits_ui
from desk_sentry.ui.main_window import MainWindow
from desk_sentry.ui.visits import PhotoDialog, VisitWindow, enlarged_photo
from desk_sentry.visits import RETENTION_DAYS, VisitLog


def _window(qtbot, settings: Settings | None = None, saved: list[Settings] | None = None):
    sink = saved if saved is not None else []
    window = MainWindow(settings or Settings(), sink.append)
    qtbot.addWidget(window)
    return window


# ------------------------------------------------------------------ main window
def test_toolbar_title_is_not_elided_when_there_is_room(qtbot) -> None:
    window = _window(qtbot)
    window.resize(1180, 640)
    window.show()
    assert window._toolbar_title.text() == "Desk Sentry"


def test_toolbar_title_still_elides_when_squeezed(qtbot) -> None:
    window = _window(qtbot)
    window.show()
    title = window._toolbar_title
    # Relative to the text: the ellipsis glyph and how much of the title fits
    # depend on the fonts of the host running the tests.
    title.setFixedWidth(title._text_width() * 2 // 3)
    title._refresh_text()
    assert title.text() and len(title.text()) < len(title.full_text)
    assert title.full_text == "Desk Sentry"


@pytest.mark.parametrize("status", [Status.NO_CAMERA, Status.ERROR])
def test_arm_button_does_not_claim_to_watch_without_detection(qtbot, status: Status) -> None:
    window = _window(qtbot)
    window.show()
    window.show_snapshot(Snapshot(Status.CLEAR))
    assert window.arm_button.text() == "監看中"
    window.show_snapshot(Snapshot(status))
    assert window.arm_button.text() == "無法監看"
    window.show_snapshot(Snapshot(Status.CLEAR))
    assert window.arm_button.text() == "監看中"


def test_camera_picker_uses_the_full_row_and_shows_the_name_as_tooltip(qtbot) -> None:
    name = "Logitech BRIO Ultra HD Webcam (046d:085e)"
    window = MainWindow(
        Settings(),
        lambda _settings: None,
        list_cameras=lambda: [SimpleNamespace(index=0, id="cam-1", name=name)],
    )
    qtbot.addWidget(window)
    window.resize(1180, 640)
    window.show()
    qtbot.waitUntil(lambda: window.camera.currentText() == name, timeout=3000)
    assert window.camera.toolTip() == name
    assert window.camera.width() > theme.D["dropdown_width"] * 1.5


def test_away_state_tells_a_seated_user_how_to_fix_the_seat(qtbot) -> None:
    window = _window(qtbot)
    window.show()
    frame = np.zeros((90, 160, 3), dtype=np.uint8)
    window.show_snapshot(Snapshot(Status.AWAY, frame=frame))
    assert "點一下畫面中的自己" in window._info_hint.full_text
    window.show_snapshot(Snapshot(Status.CLEAR, frame=frame))
    assert "重新指定座位" in window._info_hint.full_text


# ------------------------------------------------- away features need the seat
def test_turning_away_guard_on_also_turns_self_exclusion_on(qtbot) -> None:
    saved: list[Settings] = []
    window = _window(qtbot, Settings(exclude_self=False), saved)
    window.away_guard.setChecked(True)
    assert saved[-1].away_guard and saved[-1].exclude_self
    assert window.exclude_self.isChecked()


def test_choosing_an_away_action_also_turns_self_exclusion_on(qtbot) -> None:
    saved: list[Settings] = []
    window = _window(qtbot, Settings(exclude_self=False), saved)
    window.away_action.setCurrentIndex(window.away_action.findData("lock"))
    assert saved[-1].away_action == "lock" and saved[-1].exclude_self


def test_away_guard_warns_when_self_exclusion_is_switched_off_afterwards(qtbot) -> None:
    window = _window(qtbot, Settings(away_guard=True))
    assert "拍一張照片" in window.away_guard_hint.text()
    window.exclude_self.setChecked(False)
    assert not window.settings.exclude_self and window.settings.away_guard
    assert "排除坐在鏡頭前的自己" in window.away_guard_hint.text()
    window.exclude_self.setChecked(True)
    assert "拍一張照片" in window.away_guard_hint.text()


def test_unrelated_changes_do_not_force_self_exclusion(qtbot) -> None:
    saved: list[Settings] = []
    window = _window(qtbot, Settings(exclude_self=False), saved)
    window.update_settings(sound=False)
    window.update_settings(away_guard=False)
    window.update_settings(away_action="none")
    assert not saved[-1].exclude_self


# ------------------------------------------------------------- mark shortcuts
def test_mark_shortcut_without_diagnostics_explains_itself_once() -> None:
    shown: list[str] = []
    app = SimpleNamespace(
        window=SimpleNamespace(settings=Settings(diagnostics=False)),
        _notify=lambda _title, text, _icon, _timeout: shown.append(text),
    )
    DeskSentryApp.mark(app, "false_alarm")  # type: ignore[arg-type]
    DeskSentryApp.mark(app, "real")  # type: ignore[arg-type]
    assert len(shown) == 1 and "診斷記錄" in shown[0]


def test_mark_shortcut_hints_name_the_requirement(qtbot) -> None:
    window = _window(qtbot)
    assert all("診斷記錄" in hint.text() for hint in window._mark_hotkey_hints.values())


# ------------------------------------------------------------------ visit log
def _log(directory) -> VisitLog:
    log = VisitLog(
        directory,
        protect=lambda data: data[::-1],
        unprotect=lambda data: data[::-1],
    )
    log.configure(save=True, retention_days=RETENTION_DAYS)
    return log


def _photo(value: int) -> np.ndarray:
    return np.full((90, 120, 3), value, dtype=np.uint8)


def _answer(monkeypatch, delete: bool) -> list[str]:
    asked: list[str] = []

    def confirm(_parent, _title, text):
        asked.append(text)
        return delete

    monkeypatch.setattr(visits_ui, "confirm_delete", confirm)
    return asked


def test_delete_confirmation_speaks_chinese_and_defaults_to_cancel(qtbot, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_exec(box: QMessageBox) -> int:
        seen["buttons"] = sorted(button.text() for button in box.buttons())
        seen["default"] = box.defaultButton().text()
        seen["escape"] = box.escapeButton().text()
        next(button for button in box.buttons() if button.text() == "刪除").click()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    parent = QWidget()
    qtbot.addWidget(parent)
    assert visits_ui.confirm_delete(parent, "刪除照片", "要刪除嗎？") is True
    assert seen == {"buttons": sorted(["刪除", "取消"]), "default": "取消", "escape": "取消"}


def test_one_visit_photo_can_be_deleted_without_wiping_the_rest(
    qtbot, tmp_path, monkeypatch
) -> None:
    log = _log(tmp_path)
    now = time.time()
    first = log.add(1, _photo(40), seated=False, taken_at=now - 60)
    second = log.add(2, _photo(200), seated=True, taken_at=now)
    window = VisitWindow(log)
    qtbot.addWidget(window)
    changed: list[bool] = []
    window.on_cleared = lambda: changed.append(True)
    assert [card.visit.key for card in window.cards] == [second, first]  # newest first
    asked = _answer(monkeypatch, delete=True)

    window.cards[0].delete_button.click()

    assert len(asked) == 1 and "無法復原" in asked[0]

    assert [visit.key for visit in log.items()] == [first]
    assert [card.visit.key for card in window.cards] == [first]
    assert [path.stem for path in tmp_path.glob("*.dsv")] == [first]
    assert changed == [True]
    assert log.remove(second) is False  # already gone: harmless


def test_declining_the_delete_keeps_the_photo(qtbot, tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    key = log.add(1, _photo(40), seated=False, taken_at=time.time())
    window = VisitWindow(log)
    qtbot.addWidget(window)
    _answer(monkeypatch, delete=False)

    window.cards[0].delete_button.click()

    assert [visit.key for visit in log.items()] == [key]
    assert [path.stem for path in tmp_path.glob("*.dsv")] == [key]


def test_empty_visit_log_explains_itself_and_cannot_be_cleared(qtbot, tmp_path) -> None:
    window = VisitWindow(_log(tmp_path))
    qtbot.addWidget(window)
    window.show()
    assert window.empty.isVisible() and not window.clear_button.isEnabled()
    assert "離座看守" in window.empty_detail.text()


def test_visit_window_keeps_the_app_button_styles(qtbot, tmp_path) -> None:
    window = VisitWindow(_log(tmp_path))
    qtbot.addWidget(window)
    # A selector-less rule here would cascade into (and flatten) every button.
    assert window.styleSheet().lstrip().startswith("#visitWindow")


def test_clicking_a_visit_photo_opens_it_larger(qtbot, tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    log.add(1, _photo(90), seated=False, taken_at=time.time())
    window = VisitWindow(log)
    qtbot.addWidget(window)
    window.show()
    opened: list[PhotoDialog] = []
    monkeypatch.setattr(
        PhotoDialog, "exec", lambda self: opened.append(self) or QDialog.DialogCode.Accepted
    )

    QTest.mouseClick(window.cards[0].photo, Qt.MouseButton.LeftButton)

    assert len(opened) == 1
    shown = opened[0].photo.pixmap()
    assert shown.width() > 120 and shown.width() <= 240  # larger, never beyond 2x


@pytest.mark.parametrize(
    ("ratio", "screen_px", "logical"),
    [(1.0, 240, 240), (1.25, 240, 192), (2.0, 240, 120)],  # 100 %, 125 %, 200 %
)
def test_enlarged_photo_is_at_most_2x_in_screen_pixels(
    qapp, ratio: float, screen_px: int, logical: float
) -> None:
    photo = QPixmap(120, 90)
    shown = enlarged_photo(photo, ratio, 2000, 2000)
    # Resampled once to screen pixels; display scaling must not enlarge it again.
    assert shown.width() == screen_px and shown.devicePixelRatio() == pytest.approx(ratio)
    assert shown.deviceIndependentSize().width() == pytest.approx(logical)


def test_enlarged_photo_fits_a_small_screen(qapp) -> None:
    shown = enlarged_photo(QPixmap(480, 360), 1.0, 400, 300)
    assert (shown.width(), shown.height()) == (400, 300)


def test_visit_photos_are_large_enough_to_recognise_someone() -> None:
    assert min(VISIT_PHOTO_MAX_SIZE) >= 480
