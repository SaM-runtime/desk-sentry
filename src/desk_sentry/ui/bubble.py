"""系統狀態 bubble: a real, small system monitor that doubles as the alert cue.

While the app is disguised this is the only thing on screen. It shows the time
and the CPU / memory load, like any desktop widget. The LED at its left edge is
the cue: green when nobody is near, amber when someone is behind the user, red
when someone is approaching. No camera image and no wording about people.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from time import monotonic

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QGuiApplication,
    QHideEvent,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from desk_sentry.sentry import Status
from desk_sentry.sysinfo import SystemSampler, SystemStats, format_uptime
from desk_sentry.ui import theme

SAMPLE_INTERVAL_MS = 2000
LED_HOLD_MS = 2000
DEMO_STEP_MS = 1100
POSITION_SAVE_DELAY_MS = 300
DRAG_THRESHOLD = 4
_MARGIN = theme.D["mini_screen_margin"]
_ACTIVE = (Status.NOTICE, Status.ALERT, Status.APPROACHING)
_QUIET_LED = theme.BUBBLE_LED[Status.CLEAR]

WIDTH = theme.D["bubble_width"]
HEIGHT = theme.D["bubble_height"]
DETAIL_HEIGHT = theme.D["bubble_detail_height"]


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{round(value)}%"


class StatusBubble(QWidget):
    def __init__(
        self,
        *,
        sampler: SystemSampler | None = None,
        clock: Callable[[], datetime] = datetime.now,
        embedded_in: QWidget | None = None,
    ) -> None:
        self.embedded = embedded_in is not None
        if embedded_in is not None:
            # A look-only copy inside the settings page, for the LED preview.
            super().__init__(embedded_in)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        else:
            super().__init__(
                None,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool,
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setWindowTitle(theme.DISGUISE_NAME)
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self._sampler = sampler or SystemSampler()
        self._clock = clock
        self.stats = self._sampler.sample()
        self.expanded = False
        self.paused = False
        self._status = Status.PAUSED
        self.led_color = theme.BUBBLE_LED[Status.PAUSED]
        self._press: QPoint | None = None
        self._dragged = False
        self.on_open: Callable[[], None] | None = None
        self.on_peek: Callable[[], None] | None = None
        self.on_toggle_paused: Callable[[], None] | None = None
        self.on_hide: Callable[[], None] | None = None
        self.on_quit: Callable[[], None] | None = None
        self.on_position: Callable[[tuple[int, int]], None] | None = None
        self.on_expanded: Callable[[bool], None] | None = None

        self._sample_timer = QTimer(self)
        self._sample_timer.setInterval(SAMPLE_INTERVAL_MS)
        self._sample_timer.timeout.connect(self.refresh)
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._release_led)
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.toggle_expanded)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(POSITION_SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self._emit_position)
        self._position_dirty = False
        self.demo_running = False
        self._demo_steps: list[Status] = []
        self._demo_finished: Callable[[], None] | None = None
        self._demo_timer = QTimer(self)
        self._demo_timer.setInterval(DEMO_STEP_MS)
        self._demo_timer.timeout.connect(self._demo_step)
        self.on_demo_step: Callable[[Status | None], None] | None = None
        self._quiet_moves_until = 0.0
        self.setFixedSize(WIDTH, HEIGHT)
        if not self.embedded:
            self.setToolTip("按一下展開，拖曳移動，右鍵開啟選單")

    # ------------------------------------------------------------- placement
    def restore(self, position: tuple[int, int] | None, *, area: QRect | None = None) -> None:
        """Go to the saved position, or to the corner of ``area`` without one.

        ``area`` is the screen the user is working on (the main window's): on a
        multi-monitor desk the primary screen may be one they are not looking at.
        """

        rect = QRect(0, 0, self.width(), self.height())
        if position is not None:
            rect.moveTo(*position)
        screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
        if position is None or not any(shown.intersects(rect) for shown in screens):
            if area is None:
                primary = QGuiApplication.primaryScreen()
                area = primary.availableGeometry() if primary else QRect(0, 0, 1280, 720)
            rect.moveTo(
                area.right() - self.width() - _MARGIN, area.bottom() - self.height() - _MARGIN
            )
        self._move_quietly(rect.topLeft())

    def place_in(self, area: QRect) -> None:
        """Show up in the corner of ``area`` for a moment; the saved position stays."""

        self._move_quietly(
            QPoint(area.right() - self.width() - _MARGIN, area.bottom() - self.height() - _MARGIN)
        )

    def follow(self, area: QRect) -> tuple[int, int] | None:
        """Move onto ``area`` (the screen the main window is now on).

        Keeps the same corner and the same distance from it, so a bubble the
        user parked bottom-right stays bottom-right on the new screen. Returns
        the new position to remember, or None when it is already on that screen.
        """

        here = self.geometry()
        if area.intersects(here):
            return None
        screen = self.screen()
        old = screen.availableGeometry() if screen is not None else area
        right_side = here.center().x() > old.center().x()
        bottom_side = here.center().y() > old.center().y()
        x = (
            area.right() - (old.right() - here.right()) - here.width() + 1
            if right_side
            else area.x() + (here.x() - old.x())
        )
        y = (
            area.bottom() - (old.bottom() - here.bottom()) - here.height() + 1
            if bottom_side
            else area.y() + (here.y() - old.y())
        )
        x = min(max(x, area.x()), area.right() - here.width() + 1)
        y = min(max(y, area.y()), area.bottom() - here.height() + 1)
        self._move_quietly(QPoint(x, y))
        return x, y

    def _move_quietly(self, point: QPoint) -> None:
        # The window system can report the move a little later: a move the app
        # made must not be saved as if the user had dragged the bubble there.
        self._quiet_moves_until = monotonic() + 0.5
        self.move(point)
        self._position_dirty = False
        self._save_timer.stop()

    def moveEvent(self, event: QMoveEvent) -> None:  # noqa: N802 - Qt API
        if self.isVisible() and not self.embedded and monotonic() >= self._quiet_moves_until:
            self._position_dirty = True
            self._save_timer.start()
        super().moveEvent(event)

    def _emit_position(self) -> None:
        if self._position_dirty and self.on_position is not None and self.isVisible():
            self.on_position((self.x(), self.y()))
        self._position_dirty = False

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API
        self.refresh()
        self._sample_timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API
        self._sample_timer.stop()
        self._click_timer.stop()
        self._demo_timer.stop()
        self.demo_running = False
        super().hideEvent(event)

    # ----------------------------------------------------------------- state
    def refresh(self) -> None:
        self.stats = self._sampler.sample()
        self.update()

    def set_stats(self, stats: SystemStats) -> None:
        self.stats = stats
        self.update()

    def set_status(self, status: Status) -> None:
        """Mirror the detector on the LED; an alert colour lingers briefly."""

        previous = self._status
        self._status = status
        if status in _ACTIVE:
            self._hold_timer.stop()
            self._set_led(theme.BUBBLE_LED[status])
        elif previous in _ACTIVE and status not in (Status.PAUSED, Status.NO_CAMERA, Status.ERROR):
            if not self._hold_timer.isActive():
                self._hold_timer.start(LED_HOLD_MS)
        elif not self._hold_timer.isActive():
            self._set_led(theme.BUBBLE_LED[status])

    def _release_led(self) -> None:
        self._set_led(theme.BUBBLE_LED[self._status])

    def _set_led(self, color: str) -> None:
        if color != self.led_color:
            self.led_color = color
            self.update()

    def demo(self, on_finished: Callable[[], None] | None = None) -> None:
        """Walk the LED through its colours so the user can learn the cue."""

        if self.demo_running:
            return  # a second click must not restart it on the first colour
        self._hold_timer.stop()
        # Starts on amber: beginning with the resting green looked like the
        # button had done nothing for the first second.
        self._demo_steps = [Status.ALERT, Status.APPROACHING, Status.PAUSED, Status.CLEAR]
        self._demo_finished = on_finished
        self.demo_running = True
        self._demo_step()
        self._demo_timer.start()

    def _demo_step(self) -> None:
        if self._demo_steps:
            status = self._demo_steps.pop(0)
            self._set_led(theme.BUBBLE_LED[status])
            if self.on_demo_step is not None:
                self.on_demo_step(status)
            return
        self._demo_timer.stop()
        self.demo_running = False
        self._set_led(theme.BUBBLE_LED[self._status])
        if self.on_demo_step is not None:
            self.on_demo_step(None)
        finished, self._demo_finished = self._demo_finished, None
        if finished is not None:
            finished()

    def toggle_expanded(self) -> None:
        self.set_expanded(not self.expanded)

    def set_expanded(self, expanded: bool) -> None:
        if expanded == self.expanded:
            return
        self.expanded = expanded
        if self.on_expanded is not None:
            self.on_expanded(expanded)
        height = HEIGHT + (DETAIL_HEIGHT if expanded else 0)
        # Grow upwards when the bubble sits in the lower half of its screen, so
        # the details never run off the bottom edge.
        screen = self.screen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        anchored_bottom = self.geometry().center().y() > area.center().y()
        bottom = self.geometry().bottom()
        self.setFixedSize(WIDTH, height)
        if anchored_bottom:
            self.move(self.x(), bottom - height + 1)
        self.update()

    # ----------------------------------------------------------- interaction
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self._dragged = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if (
            self._press is not None
            and not self._dragged
            and (event.position().toPoint() - self._press).manhattanLength() > DRAG_THRESHOLD
        ):
            self._dragged = True
            self._click_timer.stop()
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton and self._press is not None:
            if not self._dragged and not self._click_timer.isActive():
                # Wait out the double-click interval: a double click is a peek.
                self._click_timer.start(QApplication.doubleClickInterval())
            self._press = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            self._press = None
            if self.on_peek is not None:
                self.on_peek()

    def build_menu(self) -> QMenu:
        """Wording stays about a monitor: nothing here names a camera or people."""

        menu = QMenu(self)
        menu.addAction("開啟主視窗", lambda: self.on_open and self.on_open())
        menu.addAction("快速檢視", lambda: self.on_peek and self.on_peek())
        menu.addAction(
            "繼續更新" if self.paused else "暫停更新",
            lambda: self.on_toggle_paused and self.on_toggle_paused(),
        )
        menu.addSeparator()
        menu.addAction("隱藏小工具", lambda: self.on_hide and self.on_hide())
        menu.addAction("結束", lambda: self.on_quit and self.on_quit())
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802 - Qt API
        self.build_menu().exec(event.globalPos())

    # -------------------------------------------------------------- painting
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(theme.BUBBLE_BORDER, 1))
        painter.setBrush(theme.BUBBLE_FILL)
        radius = theme.D["bubble_radius"]
        painter.drawRoundedRect(body, radius, radius)

        # With the details open above (bubble anchored to the bottom), the
        # summary line stays where the pointer is: at the bottom edge.
        screen = self.screen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        summary_at_bottom = self.expanded and self.geometry().center().y() > area.center().y()
        summary_top = self.height() - HEIGHT if summary_at_bottom else 0
        self._paint_summary(painter, summary_top)
        if self.expanded:
            self._paint_details(painter, 0 if summary_at_bottom else HEIGHT)
        painter.end()

    def _font(self, size: int, *, bold: bool = False) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return font

    def _paint_summary(self, painter: QPainter, top: int) -> None:
        padding = theme.D["bubble_h_padding"]
        led = theme.D["bubble_led"]
        middle = top + HEIGHT / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.led_color))
        painter.drawEllipse(QRectF(padding, middle - led / 2, led, led))

        x = padding + led + 10
        painter.setFont(self._font(theme.FONT_SIZES["body"], bold=True))
        painter.setPen(QColor(theme.TEXT))
        clock = self._clock().strftime("%H:%M")
        clock_width = painter.fontMetrics().horizontalAdvance("00:00")
        painter.drawText(
            QRectF(x, top, clock_width + 2, HEIGHT),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            clock,
        )
        x += clock_width + 12
        painter.setPen(QPen(QColor(theme.BORDER_STRONG), 1))
        painter.drawLine(QPoint(int(x), int(middle - 7)), QPoint(int(x), int(middle + 7)))
        x += 11
        for label, value in (("CPU", self.stats.cpu_percent), ("RAM", self.stats.memory_percent)):
            painter.setFont(self._font(theme.FONT_SIZES["caption"]))
            painter.setPen(QColor(theme.TEXT_2))
            label_width = painter.fontMetrics().horizontalAdvance(label)
            painter.drawText(
                QRectF(x, top, label_width + 2, HEIGHT),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )
            x += label_width + 5
            painter.setFont(self._font(theme.FONT_SIZES["small"], bold=True))
            painter.setPen(QColor(theme.TEXT))
            value_width = painter.fontMetrics().horizontalAdvance("100%")
            painter.drawText(
                QRectF(x, top, value_width + 2, HEIGHT),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                _percent(value),
            )
            x += value_width + 8

    def _paint_details(self, painter: QPainter, top: int) -> None:
        padding = theme.D["bubble_h_padding"]
        width = self.width() - 2 * padding
        rows = (
            ("處理器", self.stats.cpu_percent, _percent(self.stats.cpu_percent)),
            (
                "記憶體",
                self.stats.memory_percent,
                "—"
                if self.stats.memory_used_gb is None or self.stats.memory_total_gb is None
                else f"{self.stats.memory_used_gb:.1f} / {self.stats.memory_total_gb:.0f} GB",
            ),
        )
        y = top + 12
        bar_height = theme.D["bubble_bar_height"]
        for label, value, text in rows:
            painter.setFont(self._font(theme.FONT_SIZES["caption"]))
            painter.setPen(QColor(theme.TEXT_2))
            painter.drawText(QRectF(padding, y, width, 14), Qt.AlignmentFlag.AlignLeft, label)
            painter.setPen(QColor(theme.TEXT))
            painter.drawText(QRectF(padding, y, width, 14), Qt.AlignmentFlag.AlignRight, text)
            y += 18
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.RAISED_HOVER))
            painter.drawRoundedRect(QRectF(padding, y, width, bar_height), 2, 2)
            if value is not None:
                painter.setBrush(QColor(theme.TEXT_2))
                painter.drawRoundedRect(
                    QRectF(padding, y, max(bar_height, width * value / 100), bar_height), 2, 2
                )
            y += bar_height + 8
        painter.setFont(self._font(theme.FONT_SIZES["caption"]))
        painter.setPen(QColor(theme.TEXT_2))
        painter.drawText(QRectF(padding, y, width, 14), Qt.AlignmentFlag.AlignLeft, "已開機")
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(
            QRectF(padding, y, width, 14),
            Qt.AlignmentFlag.AlignRight,
            format_uptime(self.stats.uptime_seconds),
        )
