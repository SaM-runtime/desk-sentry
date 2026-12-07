"""「離座紀錄」window: who came to the desk while the user was away.

A plain titled window (close button, Esc) rather than a popup, so that people
who rarely open it still recognise how to close it.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from desk_sentry.ui import theme
from desk_sentry.ui.history import thumbnail_image
from desk_sentry.visits import Visit, VisitLog

_COLUMNS = 3
_PHOTO_WIDTH = 200
_PHOTO_HEIGHT = 150


def visit_caption(visit: Visit, *, now: float | None = None) -> str:
    """「今天 14:05 · 坐到你的座位」 in the user's local time."""

    when = time.localtime(visit.taken_at)
    today = time.localtime(time.time() if now is None else now)
    same_day = (when.tm_year, when.tm_yday) == (today.tm_year, today.tm_yday)
    stamp = time.strftime("今天 %H:%M" if same_day else "%m/%d %H:%M", when)
    what = "坐到你的座位" if visit.seated else "靠近你的電腦"
    return f"{stamp} · {what}"


def storage_note(log: VisitLog) -> str:
    if log.persistent:
        where = f"照片加密存在這台電腦，{log.retention_days} 天後自動刪除"
    else:
        where = "照片只在程式開著時保留，結束程式就會消失（可在設定開啟「照片存到這台電腦」）"
    return f"{where}。最後一張常是你自己回座。"


def visits_summary(count: int) -> str:
    return f"你不在座位時，有 {count} 次有人靠近" if count else "你不在座位時沒有人靠近"


class _Photo(QLabel):
    """Thumbnail that opens the full-size photo when clicked."""

    def __init__(self, on_click: Callable[[], None]) -> None:
        super().__init__()
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("點一下放大")

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() is Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self._on_click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def confirm_delete(parent: QWidget, title: str, text: str) -> bool:
    """Ask before a delete that cannot be undone. True only for 刪除.

    Own buttons, not QMessageBox.Yes/No: no Qt translator is loaded, so the
    standard buttons would read "Yes" and "No" under a Chinese question.
    Enter and Esc both land on 取消.
    """

    box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=parent)
    delete = box.addButton("刪除", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is delete


def enlarged_photo(pixmap: QPixmap, ratio: float, max_width: int, max_height: int) -> QPixmap:
    """``pixmap`` enlarged to fit ``max_width`` x ``max_height`` logical pixels.

    Up to 2x in screen pixels: enough to see a face without inventing detail.
    Sized in device pixels and tagged with the ratio, so Windows display scaling
    does not enlarge (and resample) the photo a second time.
    """

    scale = min(2.0 / ratio, max_width / pixmap.width(), max_height / pixmap.height())
    shown = pixmap.scaled(
        max(1, round(pixmap.width() * scale * ratio)),
        max(1, round(pixmap.height() * scale * ratio)),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    shown.setDevicePixelRatio(ratio)
    return shown


class PhotoDialog(QDialog):
    """One visit photo as large as it usefully gets; Esc or a click closes it."""

    def __init__(self, visit: Visit, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(visit_caption(visit))
        self.setStyleSheet(f"QDialog {{ background: {theme.BG}; color: {theme.TEXT}; }}")
        pixmap = QPixmap.fromImage(thumbnail_image(visit.image))
        screen = (parent.screen() if parent is not None else None) or (
            QGuiApplication.primaryScreen()
        )
        available = screen.availableGeometry().size() if screen is not None else None
        max_width = int(available.width() * 0.8) if available is not None else 960
        max_height = int(available.height() * 0.8) if available is not None else 720
        ratio = screen.devicePixelRatio() if screen is not None else 1.0
        self.photo = QLabel()
        self.photo.setPixmap(enlarged_photo(pixmap, ratio, max_width, max_height))
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption = QLabel(visit_caption(visit))
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setStyleSheet(f"color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['small']}px;")
        layout = QVBoxLayout(self)
        padding = theme.SPACE_12
        layout.setContentsMargins(padding, padding, padding, padding)
        layout.setSpacing(theme.SPACE_8)
        layout.addWidget(self.photo)
        layout.addWidget(caption)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        self.accept()
        event.accept()


class _VisitCard(QFrame):
    def __init__(
        self,
        visit: Visit,
        *,
        on_open: Callable[[Visit], None] | None = None,
        on_delete: Callable[[Visit], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("visitCard")
        self.setFixedWidth(_PHOTO_WIDTH)
        self.visit = visit
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_4)
        self.photo = _Photo(lambda: on_open(visit) if on_open is not None else None)
        self.photo.setAccessibleName(f"{visit_caption(visit)}，點一下放大")
        self.photo.setFixedSize(_PHOTO_WIDTH, _PHOTO_HEIGHT)
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo.setStyleSheet(
            f"background: {theme.STAGE}; border-radius: {theme.RADIUS['control']}px;"
        )
        pixmap = QPixmap.fromImage(thumbnail_image(visit.image))
        self.photo.setPixmap(
            pixmap.scaled(
                _PHOTO_WIDTH,
                _PHOTO_HEIGHT,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.caption = QLabel(visit_caption(visit))
        self.caption.setStyleSheet(
            f"color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['small']}px;"
        )
        # One wrong or embarrassing photo should not force wiping all of them.
        self.delete_button = QPushButton("刪除")
        self.delete_button.setObjectName("textButton")
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.setAccessibleName(f"刪除 {visit_caption(visit)}")
        # Quiet until pointed at: the accent is for state and the primary action,
        # not a destructive link repeated on every photo.
        self.delete_button.setStyleSheet(
            f"QPushButton {{ color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['small']}px;"
            " padding: 0; min-width: 0; }"
            f"QPushButton:hover {{ color: {theme.TEXT}; }}"
        )
        self.delete_button.clicked.connect(
            lambda: on_delete(visit) if on_delete is not None else None
        )
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(theme.SPACE_4)
        footer.addWidget(self.caption, 1)
        footer.addWidget(self.delete_button)
        layout.addWidget(self.photo)
        layout.addLayout(footer)


class VisitWindow(QWidget):
    def __init__(self, log: VisitLog) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self.setWindowTitle("離座紀錄 - Desk Sentry")
        self.setWindowIcon(theme.app_icon())
        # Scoped to the window itself: a selector-less `background:` cascaded into
        # every child and flattened the buttons (no fill, no disabled look, and
        # the accent colour of the per-photo 刪除 lost to plain text colour).
        self.setObjectName("visitWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#visitWindow {{ background: {theme.BG}; }}")
        self._log = log
        self.on_cleared: Callable[[], None] | None = None

        self.summary = QLabel()
        self.summary.setStyleSheet(f"font-size: {theme.FONT_SIZES['title']}px; font-weight: 600;")
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {theme.TEXT_3}; font-size: {theme.FONT_SIZES['small']}px;")
        self.clear_button = QPushButton("全部刪除")
        self.clear_button.setObjectName("secondaryButton")
        self.clear_button.setFixedHeight(theme.D["control_height"])
        self.clear_button.clicked.connect(self._confirm_clear)
        self.close_button = QPushButton("關閉")
        self.close_button.setFixedHeight(theme.D["control_height"])
        self.close_button.clicked.connect(self.close)

        header = QHBoxLayout()
        header.addWidget(self.summary, 1)
        header.addWidget(self.clear_button)
        header.addWidget(self.close_button)

        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(theme.SPACE_12)
        self._grid.setVerticalSpacing(theme.SPACE_12)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        grid_host = QWidget()
        grid_host.setLayout(self._grid)
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(grid_host)

        # Same empty state as 最近提醒: what belongs here and what fills it.
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.setSpacing(0)
        # Vertical centring only: the labels take the full width and centre their
        # own text, so the wrapped hint is not squeezed into a narrow column.
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        empty_icon = QLabel()
        empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_size = theme.D["history_empty_icon"]
        empty_icon.setPixmap(
            theme.glyph_icon("mirror", theme.TEXT_3, icon_size).pixmap(icon_size, icon_size)
        )
        empty_title = QLabel("目前沒有紀錄")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_title.setStyleSheet(f"font-size: {theme.FONT_SIZES['pill']}px; font-weight: 500;")
        self.empty_detail = QLabel("開啟「離座看守」後，你離開座位時有人靠近就會拍下一張照片")
        self.empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_detail.setWordWrap(True)
        self.empty_detail.setStyleSheet(
            f"color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['small']}px;"
        )
        empty_layout.addWidget(empty_icon)
        empty_layout.addSpacing(theme.SPACE_12)
        empty_layout.addWidget(empty_title)
        empty_layout.addSpacing(theme.SPACE_4)
        empty_layout.addWidget(self.empty_detail)

        layout = QVBoxLayout(self)
        padding = theme.D["space_20"]
        layout.setContentsMargins(padding, padding, padding, padding)
        layout.setSpacing(theme.SPACE_12)
        layout.addLayout(header)
        layout.addWidget(self.note)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self._scroll, 1)
        self.cards: list[_VisitCard] = []
        self.photo_dialog: PhotoDialog | None = None
        width = _COLUMNS * _PHOTO_WIDTH + (_COLUMNS - 1) * theme.SPACE_12 + 2 * padding + 24
        self.resize(width, 560)
        self.refresh()

    def refresh(self) -> None:
        self.note.setText(storage_note(self._log))
        for card in self.cards:
            self._grid.removeWidget(card)
            card.deleteLater()
        self.cards = []
        items = self._log.items()
        for index, visit in enumerate(items):
            card = _VisitCard(visit, on_open=self.show_photo, on_delete=self.delete_one)
            self._grid.addWidget(card, index // _COLUMNS, index % _COLUMNS)
            self.cards.append(card)
        self.summary.setText(visits_summary(len(items)))
        self.empty.setVisible(not items)
        self._scroll.setVisible(bool(items))
        self.clear_button.setEnabled(bool(items))

    def _confirm_clear(self) -> None:
        if confirm_delete(self, "刪除離座紀錄", "要刪除全部照片嗎？刪除後無法復原。"):
            self.clear()

    def clear(self) -> None:
        self._log.clear()
        self.refresh()
        if self.on_cleared is not None:
            self.on_cleared()

    def delete_one(self, visit: Visit) -> None:
        """Remove a single photo after confirming; the rest stay.

        A delete cannot be undone (the encrypted file goes too), so it asks
        first, the same way 全部刪除 does.
        """

        if not confirm_delete(
            self, "刪除照片", f"要刪除「{visit_caption(visit)}」這張照片嗎？刪除後無法復原。"
        ):
            return
        self._log.remove(visit.key)
        self.refresh()
        if self.on_cleared is not None:
            self.on_cleared()

    def show_photo(self, visit: Visit) -> None:
        dialog = PhotoDialog(visit, self)
        self.photo_dialog = dialog  # reachable for tests; replaced on the next open
        dialog.exec()

    def open(self) -> None:
        self.refresh()
        self.show()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)
