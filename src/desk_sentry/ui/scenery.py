"""桌面佈景: bubbles of light that stand for the people behind the user.

Another way to be told without showing the camera. Every person the detector
is tracking becomes one bubble: where it floats left-to-right is where they are
in the (mirrored) picture, how big and low it is says how close they are, and
its colour is what the detector thinks of them. The small lamp at the bottom
centre is the user. To anyone else it is an ambient desktop decoration.

Only positions, sizes and roles reach this widget: never a frame, a face or a
crop. It inherits the bubble's window behaviour (frameless, on top, draggable,
remembered position, the same neutral menu).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from desk_sentry.engine import TrackView
from desk_sentry.sentry import Role, Status
from desk_sentry.ui import motion, theme
from desk_sentry.ui.bubble import StatusBubble

WIDTH = theme.D["scenery_width"]
HEIGHT = theme.D["scenery_height"]
FRAME_MS = 50
DEMO_SECONDS = 6.0
_MIN_BUBBLE, _MAX_BUBBLE = 5.0, 27.0  # radius in px, far to near
_FADE_PER_FRAME = 0.12
_EASE = 0.28
_STOPPED = (Status.PAUSED, Status.NO_CAMERA, Status.ERROR)

# What the user reads; a passer-by sees jackets of different colours.
FIGURE_COLOR = {
    Role.FAR: "#8793A3",
    Role.PENDING: "#8793A3",
    Role.PASSING: "#7AA2F7",
    Role.STILL: "#7AA2F7",
    Role.KNOWN: "#3DD6B5",
    Role.INTRUDER: theme.STATUS_COLOR[Status.ALERT],
    Role.APPROACHING: theme.STATUS_COLOR[Status.APPROACHING],
}
_FAINT = (Role.FAR, Role.PENDING)


@dataclass
class _Figure:
    x: float  # 0..1 across the strip, already mirrored
    size: float  # 0..1, share of the frame height the person fills
    role: Role
    target_x: float
    target_size: float
    alpha: float = 0.0
    leaving: bool = False
    walked: float = 0.0  # distance covered, drives the leg swing


def demo_tracks(t: float) -> tuple[TrackView, ...]:
    """One visitor: crosses far away, comes close, walks up to the desk, leaves."""

    if t < 0.4 or t >= 5.4:
        return ()
    if t < 1.8:
        k = (t - 0.4) / 1.4
        role, x, height = Role.PASSING, 0.06 + 0.16 * k, 0.16
    elif t < 3.2:
        k = (t - 1.8) / 1.4
        role, x, height = Role.INTRUDER, 0.22 + 0.10 * k, 0.16 + 0.26 * k
    elif t < 4.4:
        k = (t - 3.2) / 1.2
        role, x, height = Role.APPROACHING, 0.32 + 0.06 * k, 0.42 + 0.36 * k
    else:
        k = (t - 4.4) / 1.0
        role, x, height = Role.INTRUDER, 0.38 - 0.34 * k, 0.78 - 0.5 * k
    return (TrackView(1, (x - 0.05, 1.0 - height, x + 0.05, 1.0), role, 0.9),)


class SceneryStrip(StatusBubble):
    def __init__(self, *, embedded_in: QWidget | None = None) -> None:
        super().__init__(embedded_in=embedded_in)
        self._figures: dict[int, _Figure] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(FRAME_MS)
        self._frame_timer.timeout.connect(self._advance)
        self._demo_started: float | None = None
        self._cloud_phase = 0
        self._scene_demo_finished: Callable[[], None] | None = None
        self.setFixedSize(WIDTH, HEIGHT)
        if not self.embedded:
            self.setWindowTitle(theme.SCENERY_NAME)
            self.setToolTip("拖曳移動，右鍵開啟選單")

    # The system-monitor parts of the bubble do not apply here.
    def refresh(self) -> None:
        self.update()

    def toggle_expanded(self) -> None:
        return

    def set_expanded(self, expanded: bool) -> None:
        return

    # ----------------------------------------------------------------- state
    def set_scene(self, tracks: Iterable[TrackView], status: Status) -> None:
        """Take the detector's current people; the user's own track is not drawn."""

        self._status = status
        if self._demo_started is not None:
            return
        self._apply(tracks)

    def _apply(self, tracks: Iterable[TrackView]) -> None:
        live: set[int] = set()
        for track in tracks:
            if track.role is Role.SELF:
                continue
            x1, y1, x2, y2 = track.box
            # Mirrored like the preview: someone at the user's left appears left.
            target_x = min(0.97, max(0.03, 1.0 - (x1 + x2) / 2))
            target_size = min(1.0, max(0.0, y2 - y1))
            live.add(track.track_id)
            figure = self._figures.get(track.track_id)
            if figure is None:
                self._figures[track.track_id] = _Figure(
                    target_x, target_size, track.role, target_x, target_size
                )
            else:
                figure.target_x, figure.target_size = target_x, target_size
                figure.role, figure.leaving = track.role, False
        for track_id, figure in self._figures.items():
            if track_id not in live:
                figure.leaving = True
        if not motion.animations_enabled():
            self._settle()
        elif self._figures and self.isVisible() and not self._frame_timer.isActive():
            self._frame_timer.start()
        self.update()

    def _settle(self) -> None:
        """No animation: figures are simply where the detector says they are."""

        for track_id in [k for k, f in self._figures.items() if f.leaving]:
            del self._figures[track_id]
        for figure in self._figures.values():
            figure.x, figure.size, figure.alpha = figure.target_x, figure.target_size, 1.0

    def _advance(self) -> None:
        if self._demo_started is not None:
            elapsed = monotonic() - self._demo_started
            if elapsed >= DEMO_SECONDS:
                self._demo_started = None
                self._figures.clear()
                finished, self._scene_demo_finished = self._scene_demo_finished, None
                if finished is not None:
                    finished()
            else:
                self._apply(demo_tracks(elapsed))
        self._cloud_phase += 1
        for track_id in list(self._figures):
            figure = self._figures[track_id]
            step = (figure.target_x - figure.x) * _EASE
            figure.x += step
            figure.walked += abs(step) * WIDTH
            figure.size += (figure.target_size - figure.size) * _EASE
            if figure.leaving:
                figure.alpha -= _FADE_PER_FRAME
                if figure.alpha <= 0:
                    del self._figures[track_id]
            else:
                figure.alpha = min(1.0, figure.alpha + _FADE_PER_FRAME)
        if not self._figures and self._demo_started is None:
            self._frame_timer.stop()
        self.update()

    @property
    def figures(self) -> dict[int, tuple[float, float, Role]]:
        """Where each figure is heading: (x, size, role) by track id."""

        return {
            track_id: (figure.target_x, figure.target_size, figure.role)
            for track_id, figure in self._figures.items()
            if not figure.leaving
        }

    @property
    def scene_demo_running(self) -> bool:
        return self._demo_started is not None

    def demo(self, on_finished: Callable[[], None] | None = None) -> None:
        """Play one scripted visitor so the user can learn to read the scene."""

        if self._demo_started is not None:
            return
        self._figures.clear()
        self._scene_demo_finished = on_finished
        self._demo_started = monotonic()
        self._frame_timer.start()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API
        QWidget.showEvent(self, event)
        if self._figures:
            self._frame_timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API
        self._frame_timer.stop()
        self._click_timer.stop()
        self._demo_started = None
        self._scene_demo_finished = None
        QWidget.hideEvent(self, event)

    # -------------------------------------------------------------- painting
    # No characters: every person is a bubble of light. Three things carry the
    # meaning and nothing else does: where it is (left / right), how big it is
    # (how near) and its colour (what the detector thinks). The small lamp at
    # the bottom centre is the user. Drawn in code, no image files.
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = theme.D["scenery_radius"]
        clip = QPainterPath()
        clip.addRoundedRect(body, radius, radius)
        painter.setClipPath(clip)
        asleep = self._status in _STOPPED and self._demo_started is None
        back = QLinearGradient(0, 0, 0, self.height())
        back.setColorAt(0.0, QColor("#0E131B" if asleep else "#122033"))
        back.setColorAt(1.0, QColor("#0B0F15" if asleep else "#0E1826"))
        painter.fillRect(self.rect(), back)
        self._paint_depth_lines(painter, asleep)
        # Far bubbles first, so nearer ones overlap them.
        for track_id, figure in sorted(self._figures.items(), key=lambda item: item[1].size):
            self._paint_bubble(painter, track_id, figure)
        self._paint_home(painter, asleep)
        painter.setClipping(False)
        painter.setPen(QPen(theme.BUBBLE_BORDER, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(body, radius, radius)
        painter.end()

    def _home(self) -> QPointF:
        return QPointF(self.width() / 2, self.height() - 16)

    def _paint_depth_lines(self, painter: QPainter, asleep: bool) -> None:
        """Faint arcs around the user: nearer bubbles sit on the inner ones."""

        home = self._home()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for index, reach in enumerate((0.34, 0.62, 0.92)):
            pen = QPen(QColor(255, 255, 255, (9 if asleep else 20) - index * 4), 1)
            painter.setPen(pen)
            rx, ry = self.width() * reach * 0.56, self.height() * reach * 0.98
            painter.drawEllipse(home, rx, ry)

    def _paint_home(self, painter: QPainter, asleep: bool) -> None:
        home = self._home()
        painter.setPen(Qt.PenStyle.NoPen)
        if not asleep:
            glow = QRadialGradient(home, 30)
            tone = QColor(theme.ACCENT)
            tone.setAlpha(70)
            glow.setColorAt(0.0, tone)
            tone.setAlpha(0)
            glow.setColorAt(1.0, tone)
            painter.setBrush(glow)
            painter.drawEllipse(home, 30, 30)
        painter.setBrush(QColor("#3A4452") if asleep else QColor(theme.ACCENT))
        painter.drawEllipse(home, 5, 5)
        painter.setBrush(QColor(255, 255, 255, 60 if asleep else 200))
        painter.drawEllipse(QPointF(home.x() - 1.4, home.y() - 1.4), 1.5, 1.5)

    def _paint_bubble(self, painter: QPainter, track_id: int, figure: _Figure) -> None:
        near = min(1.0, figure.size / 0.8)
        radius = _MIN_BUBBLE + (_MAX_BUBBLE - _MIN_BUBBLE) * near
        x = figure.x * self.width()
        # Far away floats high and small; near sinks towards the user's lamp.
        top, bottom = 18.0, self.height() - 22.0 - radius * 0.35
        y = top + (bottom - top) * near
        y += math.sin(self._cloud_phase / 9.0 + track_id * 1.7) * (2.2 - near)  # a slow bob
        x = min(max(x, radius * 0.6), self.width() - radius * 0.6)
        centre = QPointF(x, y)
        colour = QColor(FIGURE_COLOR.get(figure.role, FIGURE_COLOR[Role.PASSING]))
        faint = figure.role in _FAINT
        alerting = figure.role in (Role.INTRUDER, Role.APPROACHING)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setOpacity(figure.alpha * (0.5 if faint else 1.0))
        if alerting:  # a halo, breathing for the one walking up
            breath = 0.5 + 0.5 * math.sin(self._cloud_phase / 4.0)
            spread = radius * (1.9 + (0.35 * breath if figure.role is Role.APPROACHING else 0.0))
            halo = QRadialGradient(centre, spread)
            tone = QColor(colour)
            tone.setAlpha(110 if figure.role is Role.APPROACHING else 80)
            halo.setColorAt(0.35, tone)
            tone.setAlpha(0)
            halo.setColorAt(1.0, tone)
            painter.setBrush(halo)
            painter.drawEllipse(centre, spread, spread)
        fill = QRadialGradient(QPointF(x - radius * 0.35, y - radius * 0.4), radius * 1.5)
        fill.setColorAt(0.0, colour.lighter(165))
        fill.setColorAt(0.55, colour)
        fill.setColorAt(1.0, colour.darker(150))
        painter.setBrush(fill)
        painter.drawEllipse(centre, radius, radius)
        painter.setBrush(QColor(255, 255, 255, 150))  # the glint that makes it a bubble
        painter.drawEllipse(
            QPointF(x - radius * 0.36, y - radius * 0.40), radius * 0.22, radius * 0.15
        )
        painter.setOpacity(1.0)
