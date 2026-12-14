"""Build the README demo animation from the app's real widgets.

With ``--video`` the picture is a real clip and everything shown about it is
what the shipped engine decided while watching that clip: the detector, the
tracker and the alert rules run on it in real time (tools/video_replay.py), and
their snapshots drive the main window, the pop-up mirror, the 系統狀態 bubble
and the 桌面佈景. Nothing is scripted; a second run can differ by a frame or
two, exactly as the live app would.

Without ``--video`` the picture is a drawn scene and the statuses follow a
fixed script: an illustration, kept for tests and for building without footage.

The clip itself is not part of the repository. The README demo uses
"A Man Walking Inside an Office" by cottonbro studio from Pexels
(https://www.pexels.com/video/a-man-walking-inside-an-office-5483203/, Pexels
License), chosen because the walker is a backlit silhouette nobody could
recognise.

Usage: python tools/make_demo.py [docs/demo.webp] [--video clip.mp4]

Animated WebP by default: the same frames as a GIF are about ten times larger.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_shots import _load_ui_fonts  # noqa: E402

from desk_sentry.config import Settings  # noqa: E402
from desk_sentry.engine import Snapshot, TrackView  # noqa: E402
from desk_sentry.sentry import Role, Status  # noqa: E402
from desk_sentry.sysinfo import SystemSampler, SystemStats  # noqa: E402
from desk_sentry.ui import motion, theme  # noqa: E402
from desk_sentry.ui.bubble import StatusBubble  # noqa: E402
from desk_sentry.ui.main_window import MainWindow  # noqa: E402
from desk_sentry.ui.mirror_view import MirrorView  # noqa: E402
from desk_sentry.ui.overlays import MirrorPopup  # noqa: E402
from desk_sentry.ui.scenery import SceneryStrip  # noqa: E402

WIDTH, HEIGHT = 1000, 620
FPS = 10
REAL_SCENE_SECONDS = 13.0  # of the clip, shown once per scene
MIN_REAL_SECONDS = 3.0  # shorter than this and the later scenes would be empty
SCENE_W, SCENE_H = 640, 360
_LED_CAPTION = {
    Status.CLEAR: "綠燈：沒有人靠近",
    Status.WATCHING: "綠燈：沒有人靠近",
    Status.ALERT: "橘燈：後方有人",
    Status.APPROACHING: "紅燈：有人正在接近",
}


# ------------------------------------------------------------------ the script
@dataclass(frozen=True)
class Beat:
    """Where the walker is at one moment of the 5-second approach."""

    status: Status
    x: float  # centre, fraction of the frame width
    height: float  # body height, fraction of the frame height; 0 = out of view


def beat(t: float) -> Beat:
    """A person walks in far away, comes closer behind the user, then leaves."""

    if t < 0.6:
        return Beat(Status.CLEAR, 0.0, 0.0)
    if t < 1.8:  # far away, crossing: noticed, not worth a warning
        k = (t - 0.6) / 1.2
        return Beat(Status.WATCHING, 0.96 - 0.14 * k, 0.26)
    if t < 3.0:  # near and moving
        k = (t - 1.8) / 1.2
        return Beat(Status.ALERT, 0.82 - 0.06 * k, 0.26 + 0.24 * k)
    if t < 4.0:  # coming straight at the desk
        k = (t - 3.0) / 1.0
        return Beat(Status.APPROACHING, 0.76 - 0.02 * k, 0.50 + 0.30 * k)
    if t < 4.6:  # walks off
        k = (t - 4.0) / 0.6
        return Beat(Status.ALERT, 0.74 + 0.30 * k, 0.80 - 0.10 * k)
    return Beat(Status.CLEAR, 0.0, 0.0)


def scene(moment: Beat) -> np.ndarray:
    """A drawn office: grey wall, floor, the user's silhouette and one walker."""

    y = np.linspace(0, 1, SCENE_H)[:, None]
    x = np.linspace(0, 1, SCENE_W)[None, :]
    image = np.stack(
        [74 + 36 * y + 10 * x, 80 + 30 * y + 6 * x, 90 + 22 * y + 0 * x], axis=-1
    ).astype(np.float32)
    image[int(SCENE_H * 0.64) :, :] *= 0.72  # floor
    yy, xx = np.ogrid[:SCENE_H, :SCENE_W]
    # a door and a window, so the room reads as a room
    image[int(SCENE_H * 0.18) : int(SCENE_H * 0.64), int(SCENE_W * 0.06) : int(SCENE_W * 0.19)] *= (
        0.86
    )
    image[int(SCENE_H * 0.14) : int(SCENE_H * 0.40), int(SCENE_W * 0.56) : int(SCENE_W * 0.72)] *= (
        1.16
    )
    if moment.height > 0:
        top = 1.0 - moment.height if moment.height > 0.62 else 0.66 - moment.height * 0.72
        body_w = moment.height * 0.30
        head_r = moment.height * 0.105 * SCENE_H
        cx = moment.x * SCENE_W
        head_y = top * SCENE_H + head_r
        head = (yy - head_y) ** 2 + (xx - cx) ** 2 <= head_r**2
        body = (
            (np.abs(xx - cx) <= body_w * SCENE_W / 2)
            & (yy >= head_y + head_r * 0.9)
            & (yy <= (top + moment.height) * SCENE_H)
        )
        image[head | body] = image[head | body] * 0.42 + np.array([34, 38, 46]) * 0.34
    # the user, large in the foreground
    body = ((xx - SCENE_W * 0.42) / (SCENE_W * 0.21)) ** 2 + (
        (yy - SCENE_H * 1.06) / (SCENE_H * 0.56)
    ) ** 2 <= 1
    image[body] = image[body] * 0.3 + np.array([40, 44, 54]) * 0.7
    head = ((xx - SCENE_W * 0.42) / (SCENE_W * 0.078)) ** 2 + (
        (yy - SCENE_H * 0.41) / (SCENE_H * 0.165)
    ) ** 2 <= 1
    image[head] = image[head] * 0.25 + np.array([152, 124, 104]) * 0.75
    return np.clip(image, 0, 255).astype(np.uint8)


def snapshot(moment: Beat, *, started: bool = False) -> Snapshot:
    tracks = [TrackView(1, (0.25, 0.24, 0.60, 1.0), Role.SELF, 0.92)]
    if moment.height > 0:
        top = 1.0 - moment.height if moment.height > 0.62 else 0.66 - moment.height * 0.72
        half = moment.height * 0.17
        role = {
            Status.WATCHING: Role.PASSING,
            Status.ALERT: Role.INTRUDER,
            Status.APPROACHING: Role.APPROACHING,
        }[moment.status]
        tracks.append(
            TrackView(
                2,
                (
                    max(0.0, moment.x - half),
                    max(0.0, top - 0.01),
                    min(1.0, moment.x + half),
                    min(1.0, top + moment.height),
                ),
                role,
                0.84,
            )
        )
    alerting = moment.status in (Status.ALERT, Status.APPROACHING)
    return Snapshot(
        status=moment.status,
        frame=scene(moment),
        tracks=tuple(tracks),
        self_zone=(0.22, 0.2, 0.64, 1.0),
        intruders=int(alerting),
        people=len(tracks) - 1,
        camera_fps=7.5,
        latency_ms=24.0,
        alert_started=started,
    )


# ------------------------------------------------------------------- painting
def _grab(widget: QWidget) -> QPixmap:
    QApplication.processEvents()
    return widget.grab()


def _desktop(painter: QPainter) -> None:
    """A plain desktop with one ordinary document window: the thing being hidden."""

    gradient = QLinearGradient(0, 0, WIDTH, HEIGHT)
    gradient.setColorAt(0.0, QColor("#1B2735"))
    gradient.setColorAt(1.0, QColor("#0F1620"))
    painter.fillRect(0, 0, WIDTH, HEIGHT, gradient)
    painter.fillRect(0, HEIGHT - 40, WIDTH, 40, QColor(10, 14, 20, 235))  # taskbar
    painter.setPen(Qt.PenStyle.NoPen)
    for index in range(5):
        painter.setBrush(QColor(255, 255, 255, 28 if index else 60))
        painter.drawRoundedRect(QRectF(WIDTH / 2 - 100 + index * 42, HEIGHT - 31, 22, 22), 5, 5)
    window = QRectF(70, 56, 620, 440)
    painter.setBrush(QColor("#F4F5F7"))
    painter.drawRoundedRect(window, 10, 10)
    painter.setBrush(QColor("#E3E6EB"))
    painter.drawRoundedRect(QRectF(window.x(), window.y(), window.width(), 34), 10, 10)
    painter.fillRect(QRectF(window.x(), window.y() + 20, window.width(), 14), QColor("#E3E6EB"))
    for index, colour in enumerate(("#D0D5DD", "#D0D5DD", "#D0D5DD")):
        painter.setBrush(QColor(colour))
        painter.drawEllipse(QPointF(window.right() - 22 - index * 22, window.y() + 17), 5, 5)
    painter.setBrush(QColor("#C9CED6"))
    painter.drawRoundedRect(QRectF(window.x() + 32, window.y() + 62, 250, 16), 4, 4)
    widths = (520, 470, 540, 380, 0, 500, 440, 530, 300, 0, 480, 520, 360)
    for index, width in enumerate(widths):
        if width:
            painter.setBrush(QColor("#DCE0E6"))
            painter.drawRoundedRect(
                QRectF(window.x() + 32, window.y() + 104 + index * 24, width, 9), 4, 4
            )


def _font(size: int, *, bold: bool = False) -> QFont:
    font = QFont("Microsoft JhengHei UI")
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


def _caption(painter: QPainter, title: str, detail: str, *, right: bool = False) -> None:
    painter.setFont(_font(19, bold=True))
    title_width = painter.fontMetrics().horizontalAdvance(title)
    painter.setFont(_font(14))
    detail_width = painter.fontMetrics().horizontalAdvance(detail)
    width = max(title_width, detail_width) + 44
    box = QRectF(
        WIDTH - width - 44 if right else 28, HEIGHT - 132 - (40 if right else 0), width, 70
    )
    painter.setPen(QPen(QColor(255, 255, 255, 30), 1))
    painter.setBrush(QColor(14, 17, 22, 236))
    painter.drawRoundedRect(box, 12, 12)
    painter.setPen(QColor(theme.TEXT))
    painter.setFont(_font(19, bold=True))
    painter.drawText(box.adjusted(22, 12, 0, 0), Qt.AlignmentFlag.AlignLeft, title)
    painter.setPen(QColor(theme.TEXT_2))
    painter.setFont(_font(14))
    painter.drawText(box.adjusted(22, 42, 0, 0), Qt.AlignmentFlag.AlignLeft, detail)


def _edge_glow(painter: QPainter, colour: str, strength: float) -> None:
    for inset, alpha in ((0, 150), (3, 80), (7, 40)):
        pen = QPen(QColor(colour), 4)
        tone = QColor(colour)
        tone.setAlpha(int(alpha * strength))
        pen.setColor(tone)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(
            QRectF(inset + 2, inset + 2, WIDTH - 2 * inset - 4, HEIGHT - 2 * inset - 4)
        )


def _canvas() -> QImage:
    image = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
    image.fill(QColor(theme.BG))
    return image


def _to_bgr(image: QImage) -> np.ndarray:
    converted = image.convertToFormat(QImage.Format.Format_RGB888)
    data = np.frombuffer(converted.constBits(), dtype=np.uint8)
    rows = data.reshape(converted.height(), converted.bytesPerLine())[:, : converted.width() * 3]
    rgb = rows.reshape(converted.height(), converted.width(), 3)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


# --------------------------------------------------------------------- scenes
def _mirror_scene(popup: MirrorPopup) -> list[QImage]:
    """Normal mode: the mirror pops up in the corner while someone is near."""

    frames: list[QImage] = []
    shown = 0.0  # 0..1, slide-in progress
    last = Status.CLEAR
    picture: QPixmap | None = None
    for index in range(int(5.6 * FPS)):
        t = index / FPS
        moment = beat(t)
        alerting = moment.status in (Status.ALERT, Status.APPROACHING)
        if alerting:
            popup.update_snapshot(snapshot(moment, started=last not in (Status.ALERT,)))
            picture = _grab(popup)
        shown = min(1.0, shown + 0.34) if alerting else max(0.0, shown - 0.2)
        last = moment.status
        image = _canvas()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _desktop(painter)
        if alerting:
            _edge_glow(painter, theme.STATUS_COLOR[moment.status], 0.9 if index % 6 < 4 else 0.45)
        if picture is not None and shown > 0:
            painter.setOpacity(shown)
            x = WIDTH - picture.width() - 14 + (1 - shown) * 40
            painter.drawPixmap(int(x), 14, picture)
            painter.setOpacity(1.0)
        _caption(painter, "有人從身後靠近，角落彈出後照鏡", "遠處經過的人只標示，走近才提醒")
        painter.end()
        frames.append(image)
    popup.hide()
    return frames


def _bubble_scene(bubble: StatusBubble) -> list[QImage]:
    """Disguised: only the LED of an ordinary-looking system monitor changes."""

    frames: list[QImage] = []
    for index in range(int(5.6 * FPS)):
        t = index / FPS
        moment = beat(t)
        bubble.led_color = theme.BUBBLE_LED[moment.status]
        bubble.set_stats(
            SystemStats(
                18.0 + 9 * abs(np.sin(index / 7)), 61.0 + 2 * np.sin(index / 11), 9.8, 16.0, 97_260
            )
        )
        small = _grab(bubble)
        image = _canvas()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        _desktop(painter)
        position = QPointF(WIDTH - small.width() - 22, HEIGHT - 40 - small.height() - 16)
        painter.drawPixmap(position, small)
        # A 2x copy with a pointer line: the real bubble is too small to read in a README.
        zoom = QRectF(WIDTH - 2 * small.width() - 60, 150, 2 * small.width(), 2 * small.height())
        painter.setPen(QPen(QColor(255, 255, 255, 60), 1, Qt.PenStyle.DashLine))
        painter.drawLine(
            QPointF(zoom.center().x(), zoom.bottom() + 6),
            QPointF(position.x() + small.width() / 2, position.y() - 6),
        )
        painter.drawPixmap(zoom, small, QRectF(small.rect()))
        painter.setFont(_font(16, bold=True))
        label = _LED_CAPTION[moment.status]
        tag = QRectF(
            zoom.x(), zoom.y() - 40, painter.fontMetrics().horizontalAdvance(label) + 28, 32
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(14, 17, 22, 236))
        painter.drawRoundedRect(tag, 9, 9)
        painter.setPen(QColor(bubble.led_color))
        painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, label)
        _caption(painter, "偽裝成系統狀態小工具", "桌面只留時間、CPU 與記憶體；燈號變色就是提醒")
        painter.end()
        frames.append(image)
    return frames


_ORB_CAPTION = {
    Status.CLEAR: "沒有光球：沒有人靠近",
    Status.WATCHING: "藍色小光球：遠處有人經過",
    Status.ALERT: "橘色光球：後方有人",
    Status.APPROACHING: "紅色大光球：有人正在接近",
}


def _scenery_scene(scenery: SceneryStrip) -> list[QImage]:
    """桌面佈景: the same approach told with bubbles of light, no picture at all."""

    frames: list[QImage] = []
    for index in range(int(5.6 * FPS)):
        moment = beat(index / FPS)
        scenery.set_scene(snapshot(moment).tracks, moment.status)
        small = _grab(scenery)
        image = _canvas()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        _desktop(painter)
        position = QPointF(WIDTH - small.width() - 22, HEIGHT - 40 - small.height() - 16)
        painter.drawPixmap(position, small)
        zoom = QRectF(
            WIDTH - 1.5 * small.width() - 40, 120, 1.5 * small.width(), 1.5 * small.height()
        )
        painter.setPen(QPen(QColor(255, 255, 255, 60), 1, Qt.PenStyle.DashLine))
        painter.drawLine(
            QPointF(zoom.center().x(), zoom.bottom() + 6),
            QPointF(position.x() + small.width() / 2, position.y() - 6),
        )
        painter.drawPixmap(zoom, small, QRectF(small.rect()))
        # On a dark tag: the enlarged copy overlaps the white document window.
        painter.setFont(_font(16, bold=True))
        label = _ORB_CAPTION[moment.status]
        tag = QRectF(
            zoom.x(), zoom.y() - 40, painter.fontMetrics().horizontalAdvance(label) + 28, 32
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(14, 17, 22, 236))
        painter.drawRoundedRect(tag, 9, 9)
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, label)
        _caption(
            painter,
            "桌面佈景：後方的人變成光球",
            "位置是左右，越大越近，顏色是判定；不顯示鏡頭畫面",
        )
        painter.end()
        frames.append(image)
    return frames


def _window_scene(window: MainWindow) -> list[QImage]:
    """The main window: live picture first, settings on six named pages."""

    frames: list[QImage] = []
    plan = (("overview", 2.4), ("alerts", 1.3), ("detection", 1.3), ("privacy", 1.5))
    elapsed = 0.0
    for page, seconds in plan:
        window.show_page(page)
        for _ in range(int(seconds * FPS)):
            moment = beat(1.0 + (elapsed % 3.6))
            window.show_snapshot(snapshot(moment))
            image = _canvas()
            painter = QPainter(image)
            painter.drawPixmap(0, 0, _grab(window))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            _caption(
                painter,
                "設定分成六頁，每頁回答一個問題",
                "總覽看畫面，其餘照「提醒、偵測、離座…」找",
                right=True,
            )
            painter.end()
            frames.append(image)
            elapsed += 1 / FPS
    return frames


# ------------------------------------------------------- real footage scenes
def real_timeline(video: Path) -> list[Snapshot]:
    """Run the engine on ``video`` and resample its snapshots to the demo's FPS."""

    import video_replay

    settings = Settings(
        armed=True, exclude_self=False, show_mirror=False, edge_flash=False, sound=False
    ).normalized()
    replayed = video_replay.replay(video, settings, keep_frames=True)
    usable = [(t, snap) for t, snap in replayed.snapshots if snap.frame is not None]
    if not usable:
        raise RuntimeError(f"the engine produced no picture for {video}")
    frames: list[Snapshot] = []
    cursor = 0
    for index in range(int(usable[-1][0] * FPS)):
        moment = index / FPS
        while cursor + 1 < len(usable) and usable[cursor + 1][0] <= moment:
            cursor += 1
        frames.append(usable[cursor][1])
    return frames


def _tag(painter: QPainter, x: float, y: float, text: str, colour: str = theme.TEXT) -> None:
    painter.setFont(_font(15, bold=True))
    box = QRectF(x, y, painter.fontMetrics().horizontalAdvance(text) + 26, 30)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(14, 17, 22, 236))
    painter.drawRoundedRect(box, 9, 9)
    painter.setPen(QColor(colour))
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


def _real_window_scene(window: MainWindow, snaps: list[Snapshot]) -> list[QImage]:
    """The main window showing the clip with the engine's boxes and status."""

    frames: list[QImage] = []
    window.show_page("overview")
    for snap in snaps:
        window.show_snapshot(snap)
        image = _canvas()
        painter = QPainter(image)
        painter.drawPixmap(0, 0, _grab(window))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _caption(
            painter,
            "有人從身後靠近時提醒你",
            "框與狀態是程式對這段影片的實際偵測結果",
            right=True,
        )
        painter.end()
        frames.append(image)
    return frames


def _real_mirror_scene(popup: MirrorPopup, snaps: list[Snapshot]) -> list[QImage]:
    """Normal mode on a desktop: the mirror pops up only while someone is near."""

    frames: list[QImage] = []
    shown = 0.0
    picture: QPixmap | None = None
    was_alerting = False
    for index, snap in enumerate(snaps):
        alerting = snap.status in (Status.ALERT, Status.APPROACHING)
        if alerting:
            popup.update_snapshot(replace(snap, alert_started=not was_alerting))
            picture = _grab(popup)
        was_alerting = alerting
        shown = min(1.0, shown + 0.34) if alerting else max(0.0, shown - 0.12)
        image = _canvas()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _desktop(painter)
        if alerting:
            _edge_glow(painter, theme.STATUS_COLOR[snap.status], 0.9 if index % 6 < 4 else 0.45)
        if picture is not None and shown > 0:
            painter.setOpacity(shown)
            painter.drawPixmap(int(WIDTH - picture.width() - 14 + (1 - shown) * 40), 14, picture)
            painter.setOpacity(1.0)
        _caption(painter, "平常不打擾，有人靠近才彈出後照鏡", "遠處經過的人只標示，走近才提醒")
        painter.end()
        frames.append(image)
    popup.hide()
    return frames


def _real_disguise_scene(
    bubble: StatusBubble, scenery: SceneryStrip, inset: MirrorView, snaps: list[Snapshot]
) -> list[QImage]:
    """偽裝 and 桌面佈景 side by side with the picture they stand for."""

    frames: list[QImage] = []
    for index, snap in enumerate(snaps):
        status = snap.status
        bubble.led_color = theme.BUBBLE_LED[status]
        bubble.set_stats(
            SystemStats(
                18.0 + 9 * abs(np.sin(index / 7)), 61.0 + 2 * np.sin(index / 11), 9.8, 16.0, 97_260
            )
        )
        scenery.set_scene(snap.tracks, status)
        inset.set_snapshot(snap)
        small_bubble, small_scene, camera = _grab(bubble), _grab(scenery), _grab(inset)
        image = _canvas()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        _desktop(painter)
        # What the user actually has on the desktop: two small widgets.
        scene_at = QPointF(
            WIDTH - small_scene.width() - 22, HEIGHT - 40 - small_scene.height() - 16
        )
        bubble_at = QPointF(
            WIDTH - small_bubble.width() - 22, scene_at.y() - small_bubble.height() - 12
        )
        painter.drawPixmap(scene_at, small_scene)
        painter.drawPixmap(bubble_at, small_bubble)
        # The camera picture beside them, only so the viewer can compare.
        frame_at = QRectF(WIDTH - camera.width() - 22, 70, camera.width(), camera.height())
        painter.drawPixmap(frame_at.topLeft(), camera)
        _tag(
            painter,
            frame_at.x(),
            frame_at.y() - 36,
            "對照用的鏡頭畫面（偽裝時不會顯示）",
            theme.TEXT_2,
        )
        _tag(
            painter,
            bubble_at.x() - 210,
            bubble_at.y() + 3,
            _LED_CAPTION.get(status, "綠燈：沒有人靠近"),
            bubble.led_color,
        )
        _caption(painter, "不想被看出來：偽裝與桌面佈景", "同一段影片，桌面上只剩燈號與光球")
        painter.end()
        frames.append(image)
    return frames


def build_real(video: Path) -> list[QImage]:
    snaps = real_timeline(video)
    if len(snaps) < MIN_REAL_SECONDS * FPS:
        raise ValueError(
            f"{video} gives only {len(snaps) / FPS:.1f} s of picture; "
            f"the demo needs at least {MIN_REAL_SECONDS:.0f} s"
        )
    popup = MirrorPopup()
    popup.move(-4000, 0)
    bubble = StatusBubble(
        sampler=SystemSampler(cpu_times=lambda: None, memory=lambda: None, uptime=lambda: None),
        clock=lambda: datetime(2026, 1, 1, 14, 32),
    )
    bubble.move(-3000, 0)
    bubble.show()
    scenery = SceneryStrip()
    scenery.move(-3000, 400)
    scenery.show()
    inset = MirrorView(radius=12, badge=True)
    inset.resize(384, 216)
    inset.move(-3000, 800)
    inset.show()
    window = MainWindow(Settings(armed=True, mirror_onboarded=True), lambda _settings: None)
    window.resize(WIDTH, HEIGHT)
    window.move(-4000, 800)
    window.show()
    QApplication.processEvents()
    # Each scene shows the same approach again: the first REAL_SCENE_SECONDS of the clip.
    span = min(len(snaps), int(REAL_SCENE_SECONDS * FPS))
    first = snaps[:span]
    # The later scenes skip the first seconds, in which nobody is near yet.
    later = first[int(2.0 * FPS) :]
    try:
        return [
            *_real_window_scene(window, first),
            *_real_mirror_scene(popup, later),
            *_real_disguise_scene(bubble, scenery, inset, later),
        ]
    finally:
        window.allow_close = True
        window.close()
        inset.close()
        scenery.close()
        bubble.close()
        popup.close()


def build() -> list[QImage]:
    popup = MirrorPopup()
    popup.move(-4000, 0)
    bubble = StatusBubble(
        sampler=SystemSampler(cpu_times=lambda: None, memory=lambda: None, uptime=lambda: None),
        clock=lambda: datetime(2026, 1, 1, 14, 32),
    )
    bubble.move(-3000, 0)
    bubble.show()
    scenery = SceneryStrip()
    scenery.move(-3000, 400)
    scenery.show()
    window = MainWindow(Settings(armed=True, mirror_onboarded=True), lambda _settings: None)
    window.resize(WIDTH, HEIGHT)
    window.move(-4000, 800)
    window.show()
    QApplication.processEvents()
    try:
        return [
            *_mirror_scene(popup),
            *_bubble_scene(bubble),
            *_scenery_scene(scenery),
            *_window_scene(window),
        ]
    finally:
        window.allow_close = True
        window.close()
        scenery.close()
        bubble.close()
        popup.close()


def main(out: Path, video: Path | None = None) -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    _load_ui_fonts()
    app.setStyleSheet(theme.STYLESHEET)  # type: ignore[attr-defined]
    # Frames are produced faster than real time: time-based easing would leave
    # the boxes trailing behind the picture, so every transition snaps.
    motion.animations_enabled = lambda: False  # type: ignore[assignment]
    frames = build_real(video) if video is not None else build()
    out.parent.mkdir(parents=True, exist_ok=True)
    animation = cv2.Animation()
    animation.frames = [_to_bgr(frame) for frame in frames]
    animation.durations = [round(1000 / FPS)] * len(frames)
    # Real footage compresses far worse than the drawn scene: a lower quality
    # keeps the README light without visible damage at this size.
    level = 70 if video is not None else 82
    quality = [cv2.IMWRITE_WEBP_QUALITY, level] if out.suffix.lower() == ".webp" else []
    if not cv2.imwriteanimation(str(out), animation, quality):
        raise RuntimeError(f"could not write {out}")
    print(f"wrote {out} ({len(frames)} frames, {out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?", type=Path, default=Path("docs/demo.webp"))
    parser.add_argument("--video", type=Path, default=None, help="real clip to run the engine on")
    arguments = parser.parse_args()
    main(arguments.out, arguments.video)
