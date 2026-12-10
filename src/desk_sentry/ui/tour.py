"""新手教學: a short guided tour of the main window for a first-time user.

A dimmed layer covers the window, one part at a time is left bright, and a
card beside it says in one or two sentences what that part is for. The tour
changes pages itself, so the user only presses 下一步. It can be skipped at any
step and replayed later from the 系統 page.

The overlay is a child of the window's root widget: it never opens a window of
its own, so it cannot end up on another screen or behind anything.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPainterPath, QPaintEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from desk_sentry.engine import Snapshot, TrackView
from desk_sentry.sentry import Role, Status
from desk_sentry.ui import theme

CARD_WIDTH = 340
SAMPLE_SIZE = (480, 270)  # width, height of the drawn stand-in picture
_GAP = 14  # between the highlighted part and the card
_PAD = 6  # bright margin around the highlighted part
_EDGE = 16  # the card keeps this far from the window edge
_SCRIM = QColor(6, 9, 13, 190)


def sample_snapshot() -> Snapshot:
    """A drawn stand-in for the camera picture, shown while the tour runs.

    A first-time user should not have a live picture of themselves and the room
    appear before anything has been explained, and neither should whoever is
    standing nearby. The tour explains the screen on this illustration instead:
    a plain room, one grey silhouette, and the box that will mark 「你」.
    """

    width, height = SAMPLE_SIZE
    y = np.linspace(0.0, 1.0, height)[:, None]
    x = np.linspace(0.0, 1.0, width)[None, :]
    picture = np.stack([58 + 22 * y + 6 * x, 64 + 20 * y + 4 * x, 74 + 16 * y + 0 * x], axis=-1)
    picture[int(height * 0.66) :, :] *= 0.78  # floor
    yy, xx = np.ogrid[:height, :width]
    body = ((xx - width * 0.5) / (width * 0.2)) ** 2 + (
        (yy - height * 1.06) / (height * 0.55)
    ) ** 2 <= 1
    head = ((xx - width * 0.5) / (width * 0.075)) ** 2 + (
        (yy - height * 0.42) / (height * 0.16)
    ) ** 2 <= 1
    picture[body | head] = np.array([112, 120, 132])
    frame = np.ascontiguousarray(np.clip(picture, 0, 255).astype(np.uint8))
    return Snapshot(
        status=Status.CLEAR,
        frame=frame,
        tracks=(TrackView(1, (0.28, 0.24, 0.72, 1.0), Role.SELF, 0.9),),
        self_zone=(0.25, 0.2, 0.75, 1.0),
    )


@dataclass(frozen=True)
class TourStep:
    """One stop: which page to open, what to point at, and what to say."""

    title: str
    body: str
    page: str | None = None  # navigation key to open first; None keeps the page
    target: Callable[[], QWidget | None] | None = None  # None: a centred card


class TourOverlay(QWidget):
    """Runs the steps over ``host`` (the main window's root widget)."""

    def __init__(
        self,
        host: QWidget,
        steps: Sequence[TourStep],
        *,
        show_page: Callable[[str], None],
        on_finished: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(host)
        self._host = host
        self._steps = tuple(steps)
        self._show_page = show_page
        self.on_finished = on_finished  # called with True when completed, False when skipped
        self.index = -1
        self._hole: QRect | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("新手教學")
        self.hide()

        self.card = QFrame(self)
        self.card.setObjectName("tourCard")
        self.card.setFixedWidth(CARD_WIDTH)
        self.card.setStyleSheet(
            f"#tourCard {{ background: {theme.RAISED}; border: 1px solid {theme.BORDER_STRONG};"
            f" border-radius: {theme.RADIUS['card']}px; }}"
        )
        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        self.progress = QLabel()
        self.progress.setStyleSheet(
            f"color: {theme.ACCENT}; font-size: {theme.FONT_SIZES['small']}px; font-weight: 600;"
        )
        layout.addWidget(self.progress)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"font-size: {theme.FONT_SIZES['title']}px; font-weight: 600;")
        layout.addWidget(self.title)
        self.body = QLabel()
        self.body.setWordWrap(True)
        self.body.setStyleSheet(f"color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['body']}px;")
        layout.addWidget(self.body)
        layout.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        self.skip_button = QPushButton("略過教學")
        self.skip_button.setObjectName("textButton")
        self.skip_button.clicked.connect(self.skip)
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)
        self.back_button = QPushButton("上一步")
        self.back_button.setObjectName("secondaryButton")
        self.back_button.clicked.connect(self.back)
        buttons.addWidget(self.back_button)
        self.next_button = QPushButton("下一步")
        self.next_button.setObjectName("primary")
        self.next_button.setMinimumWidth(88)
        self.next_button.clicked.connect(self.next)
        buttons.addWidget(self.next_button)
        layout.addLayout(buttons)
        host.installEventFilter(self)

    # ----------------------------------------------------------------- state
    @property
    def running(self) -> bool:
        return self.index >= 0

    @property
    def step(self) -> TourStep | None:
        return self._steps[self.index] if self.running else None

    def start(self) -> None:
        if not self._steps:
            return
        self.setGeometry(self._host.rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._go(0)

    def next(self) -> None:
        if not self.running:
            return
        if self.index + 1 >= len(self._steps):
            self._finish(True)
        else:
            self._go(self.index + 1)

    def back(self) -> None:
        if self.running and self.index > 0:
            self._go(self.index - 1)

    def skip(self) -> None:
        if self.running:
            self._finish(False)

    def _finish(self, completed: bool) -> None:
        self.index = -1
        self._hole = None
        self.hide()
        if self.on_finished is not None:
            self.on_finished(completed)

    def _go(self, index: int) -> None:
        self.index = index
        step = self._steps[index]
        if step.page is not None:
            self._show_page(step.page)
        last = index + 1 == len(self._steps)
        self.progress.setText(f"新手教學 {index + 1} / {len(self._steps)}")
        self.title.setText(step.title)
        self.body.setText(step.body)
        self.back_button.setVisible(index > 0)
        self.skip_button.setVisible(not last)
        self.next_button.setText("開始使用" if last else "下一步")
        self.next_button.setAccessibleName(self.next_button.text())
        self._place()

    # -------------------------------------------------------------- geometry
    def _target_rect(self) -> QRect | None:
        step = self.step
        widget = step.target() if step is not None and step.target is not None else None
        if widget is None or not widget.isVisibleTo(self._host):
            return None
        top_left = widget.mapTo(self._host, QPoint(0, 0))
        rect = QRect(top_left, widget.size()).adjusted(-_PAD, -_PAD, _PAD, _PAD)
        return rect.intersected(self.rect())

    def _place(self) -> None:
        """Leave the target bright and put the card beside it, inside the window."""

        if not self.running:
            return
        self.setGeometry(self._host.rect())
        self.card.adjustSize()
        card = self.card.size()
        hole = self._target_rect()
        self._hole = hole if hole is not None and not hole.isEmpty() else None
        area = self.rect().adjusted(_EDGE, _EDGE, -_EDGE, -_EDGE)
        if self._hole is None:
            x = area.center().x() - card.width() // 2
            y = area.center().y() - card.height() // 2
        else:
            hole = self._hole
            below = hole.bottom() + _GAP + card.height() <= area.bottom()
            above = hole.top() - _GAP - card.height() >= area.top()
            right = hole.right() + _GAP + card.width() <= area.right()
            left = hole.left() - _GAP - card.width() >= area.left()
            if below or above:
                y = hole.bottom() + _GAP if below else hole.top() - _GAP - card.height()
                x = hole.center().x() - card.width() // 2
            elif right or left:
                x = hole.right() + _GAP if right else hole.left() - _GAP - card.width()
                y = hole.center().y() - card.height() // 2
            else:  # the target fills the window: sit inside its lower right corner
                x = hole.right() - card.width() - _GAP
                y = hole.bottom() - card.height() - _GAP
        x = min(max(x, area.left()), max(area.left(), area.right() - card.width() + 1))
        y = min(max(y, area.top()), max(area.top(), area.bottom() - card.height() + 1))
        self.card.move(x, y)
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if watched is self._host and self.running and event.type() == QEvent.Type.Resize:
            self._place()
        return False

    # ----------------------------------------------------------- interaction
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.skip()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Right, Qt.Key.Key_Space):
            self.next()
        elif key == Qt.Key.Key_Left:
            self.back()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        # Clicks on the dimmed layer do nothing: the window underneath must not
        # change while it is being explained.
        event.accept()

    # -------------------------------------------------------------- painting
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        if self._hole is not None:
            hole = QPainterPath()
            hole.addRoundedRect(QRectF(self._hole), 10, 10)
            shade = shade.subtracted(hole)
        painter.fillPath(shade, _SCRIM)
        if self._hole is not None:
            painter.setPen(QColor(theme.ACCENT))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self._hole).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        painter.end()
