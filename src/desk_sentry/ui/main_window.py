"""Main window: a navigation rail, a live-mirror overview page and settings pages."""

from __future__ import annotations

import math
from collections.abc import Callable
from contextlib import suppress
from ctypes import wintypes
from dataclasses import replace
from datetime import datetime
from threading import Thread

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTime,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLayout,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from desk_sentry.build_info import get_build_info
from desk_sentry.config import MAX_TARGET_APPS, Settings
from desk_sentry.detector import Box
from desk_sentry.engine import Snapshot, TrackView
from desk_sentry.hotkey import conflicts
from desk_sentry.hotkey import parse as parse_hotkey
from desk_sentry.people import LEVEL_TEXT, Level, PeopleBook
from desk_sentry.schedule import next_boundary
from desk_sentry.sentry import Status, zone_for_point
from desk_sentry.ui import theme
from desk_sentry.ui.bubble import StatusBubble
from desk_sentry.ui.controls import (
    AppChip,
    ArmButton,
    DropDown,
    FlowLayout,
    IconButton,
    SegmentedControl,
    SettingsWheelGuard,
    Stepper,
    Switch,
)
from desk_sentry.ui.discreet import ScreenCatalog, ScreenInfo, ScreenMap, same_screen
from desk_sentry.ui.mirror_view import MirrorView
from desk_sentry.ui.people import PeopleEditor
from desk_sentry.ui.scenery import SceneryStrip
from desk_sentry.ui.system_panel import SystemPanel
from desk_sentry.ui.tour import TourOverlay, TourStep, sample_snapshot

SettingsCallback = Callable[[Settings], None]
AppLister = Callable[[], list[tuple[str, str]]]  # (exe, example window title)
CameraLister = Callable[[], list[object]]

_SENSITIVITY = [("low", "低"), ("medium", "中"), ("high", "高")]
_CAMERA_MODES = [("auto", "自動（建議）"), ("exclusive", "相容模式（獨占）")]
_AUTOMATIC_PAUSE_REASONS = ("locked", "schedule", "meeting", "manual_yield")
_SENSITIVITY_HINT = {
    "low": "約 3 公尺內有人移動才提醒",
    "medium": "約 5 公尺內有人移動就提醒（建議）",
    "high": "約 7 公尺內，遠一點也提醒",
}
_ACTIONS = [
    ("none", "不做任何事"),
    ("minimize_app", "縮小指定程式"),
    ("minimize", "最小化所有視窗"),
    ("lock", "鎖定電腦"),
    ("curtain", "蓋上黑幕"),
]
_AWAY_ACTIONS = [
    ("none", "不做任何事"),
    ("lock", "鎖定電腦"),
    ("minimize_app", "縮小目標程式"),
]
_HIDE_HOTKEY_STYLES = [("minimize", "縮小目標程式"), ("curtain", "蓋上黑幕")]
_DISCREET_CUES = [
    ("dot", "角落小點"),
    ("line", "螢幕邊緣細線"),
    ("none", "不顯示（只執行警示動作）"),
]
_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")
_AWAY_GUARD_HINT = "你離開座位時，有人靠近或坐到你的位子就拍一張照片"
_AWAY_GUARD_NEEDS_SEAT = "需要先開啟「偵測」頁「你自己」的「排除坐在鏡頭前的自己」，才能判斷你離座"
# Navigation: (key, label, glyph, one-line lead, the setting cards on that page).
# Everyday choices come first; each page answers one question a new user has.
_PAGES: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("overview", "總覽", "home", "", ()),
    ("alerts", "提醒", "bell", "有人從身後靠近時，要用什麼方式讓你知道。", ("提醒方式",)),
    (
        "detection",
        "偵測",
        "scan",
        "多遠算靠近、用哪支攝影機，以及哪些人不需要提醒。",
        ("偵測", "偵測細節", "你自己", "認得的人"),
    ),
    ("away", "離座", "seat", "你離開座位之後要做的事。", ("離座看守", "離座時自動動作")),
    (
        "privacy",
        "低調與偽裝",
        "shield",
        "不想讓旁人看出這是什麼程式時使用。偵測照常進行，只是換一種不起眼的方式告訴你。",
        ("低調模式", "偽裝", "桌面佈景"),
    ),
    (
        "actions",
        "自動動作",
        "bolt",
        "有人靠近時自動把畫面收起來，以及相關的快捷鍵與時段。",
        ("閃避", "快捷鍵", "監看時段"),
    ),
    ("system", "系統", "settings", "開機啟動、診斷記錄與更新。", ("一般", "系統")),
)
_LED_LEGEND = (
    (Status.CLEAR, "綠燈：沒有人靠近"),
    (Status.ALERT, "橘燈：後方有人"),
    (Status.APPROACHING, "紅燈：有人正在接近"),
    (Status.PAUSED, "灰燈：已暫停"),
)
_WM_EXITSIZEMOVE = 0x0232
_SEAT_HINT = "點畫面中的你可重新指定座位"
_SEAT_HINT_AWAY = "你就在座位上？點一下畫面中的自己，或等約 30 秒自動修正"
_UNKNOWN_LEVELS = [("high", LEVEL_TEXT[Level.HIGH]), ("medium", LEVEL_TEXT[Level.MEDIUM])]
_CORNERS = [
    ("top-right", "右上"),
    ("top-left", "左上"),
    ("bottom-right", "右下"),
    ("bottom-left", "左下"),
]


def _combo(items: list[tuple[str, str]], value: str) -> QComboBox:
    combo = DropDown()
    combo.setFixedSize(theme.D["dropdown_width"], theme.D["control_height"])
    for key, label in items:
        combo.addItem(label, key)
    combo.setCurrentIndex(max(0, combo.findData(value)))
    return combo


def _section(title: str) -> QLabel:
    label = QLabel(title)
    label.setObjectName("sectionTitle")
    return label


def _hint(text: str) -> QLabel:
    note = QLabel(text)
    note.setObjectName("settingHint")
    note.setWordWrap(True)
    return note


def _required_hint(row: QWidget) -> QLabel:
    hint = row.findChild(QLabel, "settingHint")
    if hint is None:
        raise RuntimeError("settings row is missing its hint label")
    return hint


def _divider() -> QFrame:
    divider = QFrame()
    divider.setObjectName("rowDivider")
    divider.setFixedHeight(theme.D["divider_height"])
    return divider


def _setting_row(
    label: str,
    widget: QWidget,
    hint: str | QLabel | None = None,
    *,
    dependent: bool = False,
    stacked: bool = False,
    notice: QLabel | None = None,
) -> QWidget:
    """A settings row: title (and hint) on the left, the control on the right.

    ``stacked`` puts the control under the title, for controls that need the
    row's width. ``hint`` may be a label the caller keeps to change its text.
    """

    if label and not widget.accessibleName():
        widget.setAccessibleName(label)
    row = QWidget()
    row.setObjectName("dependentSettingRow" if dependent else "settingRow")
    row.setMinimumHeight(theme.D["row_min_height"])
    outer = QHBoxLayout(row)
    left_margin = theme.D["row_h_padding"] + (theme.D["space_16"] if dependent else 0)
    outer.setContentsMargins(
        left_margin,
        theme.D["row_v_padding"],
        theme.D["row_h_padding"],
        theme.D["row_v_padding"],
    )
    outer.setSpacing(theme.D["space_8"])
    title = QLabel(label)
    title.setObjectName("settingTitle")
    if dependent:
        marker = QFrame()
        marker.setObjectName("dependentMarker")
        marker.setFixedSize(theme.D["dependent_marker_width"], theme.D["dependent_marker_height"])
        if stacked:
            # Level with the title line: centred on the whole row it floated
            # between the title and the control below it.
            title.ensurePolished()
            holder = QVBoxLayout()
            holder.setContentsMargins(0, 0, 0, 0)
            holder.setSpacing(0)
            holder.addSpacing(max(0, (title.sizeHint().height() - marker.height()) // 2))
            holder.addWidget(marker)
            holder.addStretch(1)
            outer.addLayout(holder)
        else:
            outer.addWidget(marker, 0, Qt.AlignmentFlag.AlignVCenter)
    copy = QVBoxLayout()
    copy.setContentsMargins(0, 0, 0, 0)
    copy.setSpacing(theme.D["space_4"])
    copy.addWidget(title)
    if hint:
        copy.addWidget(hint if isinstance(hint, QLabel) else _hint(hint))
    if notice is not None:
        copy.addWidget(notice)
    if stacked:
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme.D["space_8"])
        column.addLayout(copy)
        column.addWidget(widget)
        outer.addLayout(column, 1)
    else:
        outer.addLayout(copy, 1)
        outer.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
    return row


class _SettingsCard(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("settingsCard")
        self._content = QVBoxLayout(self)
        self._content.setContentsMargins(0, 0, 0, 0)
        self._content.setSpacing(0)

    def add_row(self, row: QWidget) -> QWidget:
        if self._content.count():
            self._content.addWidget(_divider())
        self._content.addWidget(row)
        return row


class _CameraDropDown(DropDown):
    """Camera picker that refreshes when its popup is opened."""

    popup_shown = Signal()

    def showPopup(self) -> None:  # noqa: N802 - Qt API
        self.popup_shown.emit()
        super().showPopup()


def _layout_order(widget: QWidget) -> list[QWidget]:
    """Every descendant in the order the layouts show them (not creation order)."""

    result: list[QWidget] = []

    def walk_layout(layout: QLayout) -> None:
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item is None:
                continue
            child = item.widget()
            nested = item.layout()
            if child is not None:
                walk_widget(child)
            elif nested is not None:
                walk_layout(nested)

    def walk_widget(current: QWidget) -> None:
        if current.isWindow():
            return  # a drop-down's popup list is a window of its own
        result.append(current)
        layout = current.layout()
        if layout is not None:
            walk_layout(layout)
        else:
            for child in current.findChildren(
                QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
            ):
                walk_widget(child)

    walk_widget(widget)
    return result


class _ElidedLabel(QLabel):
    """Single-line label that can shrink without raising the window minimum width."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self._full_text = text
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def _text_width(self) -> int:
        # Integer metrics round a 88.4 px title down to 88; a label exactly that
        # wide then elided it ("Desk Sent…") with the whole toolbar free.
        return math.ceil(QFontMetricsF(self.font()).horizontalAdvance(self._full_text)) + 1

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        hint = super().sizeHint()
        return QSize(self._text_width(), hint.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(0, super().minimumSizeHint().height())

    @property
    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API
        # The people count is set on every frame, mostly unchanged: only a new
        # text may change the size hint, so only then ask for a new layout.
        if text != self._full_text:
            self._full_text = text
            self.updateGeometry()
        self._refresh_text()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._refresh_text()

    def _refresh_text(self) -> None:
        shown = (
            self._full_text
            if self.width() >= self._text_width()
            else self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, max(0, self.width())
            )
        )
        QLabel.setText(self, shown)


class _MainMirrorView(MirrorView):
    """Main-stage pause presentation with automatic pauses kept non-interactive."""

    def __init__(self, *, radius: float, badge: bool, align_top: bool) -> None:
        super().__init__(radius=radius, badge=badge, align_top=align_top)
        self._pause_detail: str | None = None
        self._discreet = False

    @property
    def pause_detail(self) -> str | None:
        return self._pause_detail

    @property
    def resume_rect(self) -> QRectF:
        return QRectF(self._resume_rect)

    @property
    def retry_rect(self) -> QRectF:
        return QRectF(self._retry_rect)

    def set_automatic_pause_detail(self, detail: str | None) -> None:
        self._pause_detail = detail
        if detail is not None:
            self._resume_rect = QRectF()
            self._retry_rect = QRectF()
        self.update()

    def set_discreet(self, enabled: bool) -> None:
        self._discreet = bool(enabled)
        if self._discreet:
            self._clear_private_content()
            self.setAccessibleName("偵測中 · 畫面已隱藏")
        else:
            self.setAccessibleName("")
        self._sync_breathing()
        self.update()

    def set_snapshot(self, snapshot: Snapshot) -> None:
        if self._discreet:
            snapshot = replace(
                snapshot,
                frame=None,
                tracks=(),
                self_zone=None,
                alert_thumbnail=None,
                alert_face=None,
            )
            self._clear_private_content()
        super().set_snapshot(snapshot)

    def _clear_private_content(self) -> None:
        self._image = None
        for state in self._tracks.values():
            state.position.stop()
            state.fade.stop()
        self._tracks.clear()
        self._painted_chip_rects.clear()
        self._snapshot = replace(
            self._snapshot,
            frame=None,
            tracks=(),
            self_zone=None,
            alert_thumbnail=None,
            alert_face=None,
        )

    def _draw_no_image(self, painter: QPainter, outer: QRectF) -> None:
        if self._discreet:
            self._draw_discreet(painter, outer)
            return
        if self._snapshot.status is not Status.PAUSED or self._pause_detail is None:
            super()._draw_no_image(painter, outer)
            return

        total_height = (
            theme.NO_IMAGE_ICON
            + theme.SPACE_12
            + theme.NO_IMAGE_TITLE_HEIGHT
            + theme.SPACE_6
            + theme.NO_IMAGE_DETAIL_HEIGHT
        )
        top = outer.center().y() - total_height / 2
        icon_size = theme.NO_IMAGE_ICON
        icon = QRectF(outer.center().x() - icon_size / 2, top, icon_size, icon_size)
        theme.glyph_icon("mirror", theme.TEXT_3, icon_size).paint(painter, icon.toRect())

        title_rect = QRectF(
            outer.left(),
            icon.bottom() + theme.SPACE_12,
            outer.width(),
            theme.NO_IMAGE_TITLE_HEIGHT,
        )
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_STATUS_PX)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, "已暫停")

        detail_padding = theme.SPACING_16
        detail_rect = QRectF(
            outer.left() + detail_padding,
            title_rect.bottom() + theme.SPACE_6,
            outer.width() - 2 * detail_padding,
            theme.NO_IMAGE_DETAIL_HEIGHT,
        )
        font.setPixelSize(theme.FONT_BODY_PX)
        font.setWeight(QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_2))
        painter.drawText(detail_rect, Qt.AlignmentFlag.AlignCenter, self._pause_detail)
        self._resume_rect = QRectF()
        self._retry_rect = QRectF()

    def _draw_discreet(self, painter: QPainter, outer: QRectF) -> None:
        icon_size = theme.NO_IMAGE_ICON
        text = "偵測中 · 畫面已隱藏"
        total_height = icon_size + theme.SPACE_12 + theme.NO_IMAGE_TITLE_HEIGHT
        top = outer.center().y() - total_height / 2
        icon = QRectF(outer.center().x() - icon_size / 2, top, icon_size, icon_size)
        theme.app_icon().paint(painter, icon.toRect())

        font = QFont(self.font())
        font.setPixelSize(theme.FONT_BODY_PX)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        text_width = painter.fontMetrics().horizontalAdvance(text)
        dot_size = theme.D["dot"]
        gap = theme.SPACE_6
        group_width = dot_size + gap + text_width
        text_rect = QRectF(
            outer.center().x() - group_width / 2 + dot_size + gap,
            icon.bottom() + theme.SPACE_12,
            text_width,
            theme.NO_IMAGE_TITLE_HEIGHT,
        )
        dot = QRectF(
            text_rect.left() - gap - dot_size,
            text_rect.center().y() - dot_size / 2,
            dot_size,
            dot_size,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.STATUS_COLOR[self._snapshot.status]))
        painter.drawEllipse(dot)
        painter.setPen(QColor(theme.TEXT_2))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter, text)
        self._resume_rect = QRectF()
        self._retry_rect = QRectF()


def resolve_mirror_screen(
    reference: dict[str, str] | None, entries: list[ScreenInfo]
) -> ScreenInfo | None:
    """Match one physical monitor without guessing between indistinguishable outputs."""
    if reference is None:
        return None
    name = reference["name"]
    has_model_info = bool(reference["model"].strip() or reference["manufacturer"].strip())
    if not (reference["serial"].strip() or has_model_info or name.strip()):
        return None
    exact = [entry for entry in entries if same_screen(reference, entry.reference)]

    # A different known serial is a different display, even if the models match.
    candidates = exact or [
        entry
        for entry in entries
        if (not reference["serial"] or not entry.reference["serial"])
        and (
            not has_model_info
            or (
                entry.reference["model"] == reference["model"]
                and entry.reference["manufacturer"] == reference["manufacturer"]
            )
        )
    ]
    named = [entry for entry in candidates if name.strip() and entry.reference["name"] == name]
    if len(named) == 1:
        return named[0]
    if not exact:
        # Never identify a monitor by elimination: a lone same-model survivor may be the
        # unplugged display's twin, and live video must fall back to the primary instead.
        return None

    # A lone serial match may be the other twin left behind after an unplug.
    geometry = reference["geometry"]
    positioned = [
        entry for entry in (named or exact) if geometry and entry.reference["geometry"] == geometry
    ]
    return positioned[0] if len(positioned) == 1 else None


class MainWindow(QMainWindow):
    mirror_screen_changed = Signal()
    _camera_list_ready = Signal(int, object)

    def __init__(
        self,
        settings: Settings,
        on_settings: SettingsCallback,
        *,
        autostart: tuple[Callable[[], bool], Callable[[bool], bool]] | None = None,
        list_apps: AppLister | None = None,
        people: PeopleBook | None = None,
        display_version: str | None = None,
        screen_catalog: ScreenCatalog | None = None,
        list_cameras: CameraLister | None = None,
    ) -> None:
        super().__init__()
        self._autostart = autostart
        self._list_apps = list_apps or (lambda: [])
        self._list_cameras = list_cameras or self._default_camera_lister
        self._camera_list_generation = 0
        self._camera_retry_timer = QTimer(self)
        self._camera_retry_timer.setInterval(10_000)
        self._camera_retry_timer.timeout.connect(
            lambda: self._request_camera_list(show_loading=False)
        )
        self._camera_diagnostics = ""
        self._camera_status_presentation: tuple[str, str] | None = None
        self._camera_list_ready.connect(self._apply_camera_list)
        self._people = people
        self.screen_catalog = screen_catalog or ScreenCatalog()
        if screen_catalog is None:
            self.screen_catalog.setParent(self)
        self.on_preview_cue: Callable[[bool], None] | None = None
        self.on_preview_mirror: Callable[[], None] | None = None
        self.on_people_changed: Callable[[], None] | None = None
        self.on_check_updates: Callable[[], None] | None = None
        self.on_open_update: Callable[[], None] | None = None
        self.on_skip_update: Callable[[], None] | None = None
        self.on_open_visits: Callable[[], None] | None = None
        self.on_retry_camera: Callable[[], None] | None = None
        self._unseen_visits = 0
        self._update_checking = False
        self._display_version = display_version or get_build_info().display_version
        self._settings = settings
        self._on_settings = on_settings
        self.allow_close = False
        self._last_tracks: tuple[TrackView, ...] = ()
        self._has_frame = False
        self._initial_focus_set = False
        self.on_hide_to_tray: Callable[[], None] | None = None
        self.on_open_diagnostics: Callable[[], None] | None = None
        self.on_compact: Callable[[], None] | None = None
        self.on_history: Callable[[], None] | None = None
        self.on_hotkey: Callable[[str], bool] | None = None
        self.on_hide_hotkey: Callable[[str], bool] | None = None
        self.on_mark_hotkey: Callable[[str, str], bool] | None = None
        self.on_preview_bubble: Callable[[], None] | None = None
        self.on_page_changed: Callable[[str], None] | None = None
        self.on_user_moved: Callable[[], None] | None = None
        self.on_tour_finished: Callable[[bool], None] | None = None
        self._snapshot_during_tour: Snapshot | None = None
        self._status_before_tour = Status.PAUSED
        self._pause_reason: str | None = None
        self._narrow = False

        self._last_status = Status.PAUSED
        self.setWindowTitle("Desk Sentry 後照鏡")
        self.setWindowIcon(theme.app_icon())
        self.resize(theme.D["main_default_width"], theme.D["main_default_height"])
        self.setMinimumSize(theme.D["main_min_width"], theme.D["main_min_height"])
        self._restore_geometry(settings.window_geometry)
        self._root = QWidget()
        self._root.setObjectName("root")
        self._root.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCentralWidget(self._root)
        self._outer = QHBoxLayout(self._root)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._outer.setSpacing(0)
        self._pages = QStackedWidget()
        self._page_keys: list[str] = []
        self._page_scrolls: dict[str, QScrollArea] = {}
        self._page_columns: list[QWidget] = []
        self._nav = self._build_nav()
        self._main = self._build_main()
        self._add_page("overview", self._main)
        self._build_pages()
        self._outer.addWidget(self._nav)
        self._outer.addWidget(self._pages, 1)
        self._apply_tab_order()
        self.show_page("overview")
        self.tour = TourOverlay(
            self._root, self._tour_steps(), show_page=self.show_page, on_finished=self._tour_ended
        )
        self._render_armed()
        self._sync_discreet_ui()
        self._sync_away_guard_ui()
        self._sync_responsive_layout(force=True)
        self._request_camera_list()

    # ---------------------------------------------------------------- layout
    def _build_nav(self) -> QWidget:
        rail = QFrame()
        rail.setObjectName("navRail")
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(
            theme.D["space_8"] + 2, theme.D["space_16"], theme.D["space_8"] + 2, theme.D["space_12"]
        )
        layout.setSpacing(2)
        brand = QWidget()
        brand.setFixedHeight(theme.D["toolbar_height"])
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(theme.D["space_8"] + 2, 0, 0, 0)
        brand_layout.setSpacing(theme.D["toolbar_gap"])
        self._app_icon = QLabel()
        self._app_icon.setPixmap(
            theme.app_icon().pixmap(theme.D["toolbar_icon"], theme.D["toolbar_icon"])
        )
        self._app_icon.setFixedSize(theme.D["toolbar_icon"], theme.D["toolbar_icon"])
        brand_layout.addWidget(self._app_icon)
        self._toolbar_title = _ElidedLabel(theme.APP_NAME)
        self._toolbar_title.setObjectName("windowTitle")
        self._toolbar_title.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        brand_layout.addWidget(self._toolbar_title, 1)
        layout.addWidget(brand)
        layout.addSpacing(theme.D["space_12"])
        self.nav_buttons: dict[str, QPushButton] = {}
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for key, label, glyph, _lead, _sections in _PAGES:
            button = QPushButton(label)
            button.setObjectName("navItem")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(theme.D["nav_item_height"])
            button.setAccessibleName(label)
            button.setIconSize(QSize(theme.D["icon"], theme.D["icon"]))
            button.setProperty("navLabel", label)
            button.setProperty("navGlyph", glyph)
            button.toggled.connect(lambda _checked, button=button: self._paint_nav_icon(button))
            button.clicked.connect(lambda _checked=False, key=key: self.show_page(key))
            self._paint_nav_icon(button)
            self._nav_group.addButton(button)
            self.nav_buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)
        return rail

    @staticmethod
    def _paint_nav_icon(button: QPushButton) -> None:
        color = theme.TEXT if button.isChecked() else theme.TEXT_2
        button.setIcon(theme.glyph_icon(str(button.property("navGlyph")), color))

    def _add_page(self, key: str, page: QWidget) -> None:
        self._page_keys.append(key)
        self._pages.addWidget(page)

    def _build_main(self) -> QWidget:
        main = QWidget()
        main.setObjectName("mainContent")
        main.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(
            theme.D["main_h_padding"],
            theme.D["main_v_padding"],
            theme.D["main_h_padding"],
            theme.D["main_v_padding"],
        )
        layout.setSpacing(0)
        toolbar = QWidget()
        toolbar.setFixedHeight(theme.D["toolbar_height"])
        header = QHBoxLayout(toolbar)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(theme.D["toolbar_gap"])
        self._overview_title = QLabel("總覽")
        self._overview_title.setObjectName("pageTitle")
        header.addWidget(self._overview_title)
        header.addStretch(1)
        self.history_button = IconButton("history", "最近提醒", size=theme.D["icon_button"])
        self.history_button.clicked.connect(lambda: self.on_history() if self.on_history else None)
        header.addWidget(self.history_button)
        self.compact_button = IconButton("pip", "小鏡子模式", size=theme.D["icon_button"])
        self.compact_button.clicked.connect(lambda: self.on_compact() if self.on_compact else None)
        header.addWidget(self.compact_button)
        self.arm_button = ArmButton()
        self.arm_button.clicked.connect(self.toggle_armed)
        header.addWidget(self.arm_button)
        layout.addWidget(toolbar)
        layout.addSpacing(theme.D["space_16"])

        # MirrorView owns the visible status pill and the centered no-image state.
        # Keep these labels as hidden compatibility surfaces for existing tests.
        self._dot = QLabel()
        self._dot.hide()
        self._status_title = QLabel()
        self._status_title.hide()
        self._status_detail = QLabel()
        self._status_detail.hide()
        self.mirror = _MainMirrorView(radius=theme.D["stage_radius"], badge=True, align_top=False)
        self.mirror.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mirror.setToolTip("點一下畫面中的你，指定為「自己」")
        self.mirror.picked.connect(self._pick_self)
        resume = getattr(self.mirror, "resume_requested", None)
        if resume is not None:
            resume.connect(self._resume_if_manual)
        self.mirror.retry_requested.connect(self._retry_camera)
        self.visits_banner = QPushButton()
        self.visits_banner.setObjectName("visitsBanner")
        self.visits_banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self.visits_banner.setFixedHeight(theme.D["control_height"] + theme.D["space_8"])
        self.visits_banner.setStyleSheet(
            f"QPushButton#visitsBanner {{ background: {theme.SELECTION}; color: {theme.TEXT};"
            f" border: 1px solid {theme.ACCENT}; border-radius: {theme.RADIUS['control']}px;"
            " text-align: left; padding: 0 12px; font-weight: 600; }"
            f"QPushButton#visitsBanner:hover {{ border-color: {theme.ACCENT_HOVER}; }}"
        )
        self.visits_banner.clicked.connect(
            lambda: self.on_open_visits() if self.on_open_visits else None
        )
        self.visits_banner.hide()
        # Everything that shows what the camera sees lives in one block, so the
        # disguise can swap the whole block for the 系統狀態 panel at once.
        self._monitor_block = QWidget()
        outer_layout = layout
        layout = QVBoxLayout(self._monitor_block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._monitor_layout = layout
        outer_layout.addWidget(self._monitor_block, 1)
        self.system_panel = SystemPanel()
        self.system_panel.hide()
        outer_layout.addWidget(self.system_panel, 1)
        layout.addWidget(self.visits_banner)
        self._visits_banner_gap = QWidget()
        self._visits_banner_gap.setFixedHeight(theme.D["space_12"])
        self._visits_banner_gap.hide()
        layout.addWidget(self._visits_banner_gap)
        layout.addWidget(self.mirror, 1)
        self.leave_discreet_button = QPushButton("關閉低調模式")
        self.leave_discreet_button.setObjectName("secondaryButton")
        self.leave_discreet_button.setFixedHeight(theme.D["control_height"])
        self.leave_discreet_button.setToolTip("恢復顯示攝影機畫面與一般提醒")
        self.leave_discreet_button.clicked.connect(lambda: self._update(discreet=False))
        self.leave_discreet_button.hide()
        leave_row = QHBoxLayout()
        leave_row.setContentsMargins(0, theme.D["space_12"], 0, 0)
        leave_row.addStretch(1)
        leave_row.addWidget(self.leave_discreet_button)
        leave_row.addStretch(1)
        outer_layout.addLayout(leave_row)
        self.pause_reason = QLabel()
        self.pause_reason.setObjectName("pauseReason")
        self.pause_reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pause_reason.setStyleSheet(
            f"color: {theme.TEXT_2}; font-size: {theme.FONT_SIZES['small']}px;"
            f" padding-top: {theme.SPACING_8}px;"
        )
        self.pause_reason.hide()
        layout.addWidget(self.pause_reason)
        self._info_row = QWidget()
        info = self._info_row
        info.setFixedHeight(theme.D["stats_height"] + theme.D["space_12"])
        info_layout = QHBoxLayout(info)
        info_layout.setContentsMargins(0, theme.D["space_12"], 0, 0)
        info_layout.setSpacing(theme.D["space_4"])
        self._people_stats = _ElidedLabel("畫面中沒有其他人")
        self._people_stats.setObjectName("peopleStats")
        info_layout.addWidget(self._people_stats)
        # Position, not a middle dot, separates them: the count on the left,
        # the hint at the right edge (their greys are close on purpose: both
        # have to pass 4.5:1).
        self._info_hint = _ElidedLabel(_SEAT_HINT)
        self._info_hint.setObjectName("statsHint")
        self._info_hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._info_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        info_layout.addWidget(self._info_hint, 1)
        self._stats = QLabel("—")
        self._stats.setObjectName("stats")
        self._stats.setVisible(self._settings.diagnostics)
        info_layout.addWidget(self._stats)
        layout.addWidget(info)
        self._render_status(Snapshot(Status.PAUSED))
        return main

    def _build_pages(self) -> None:
        s = self._settings

        self.mirror_onboarding_card = _SettingsCard()
        onboarding_content = QWidget()
        onboarding_layout = QVBoxLayout(onboarding_content)
        onboarding_layout.setContentsMargins(
            theme.D["row_h_padding"],
            theme.D["row_v_padding"],
            theme.D["row_h_padding"],
            theme.D["row_v_padding"],
        )
        onboarding_layout.setSpacing(theme.D["space_8"])
        onboarding_title = QLabel("要開啟後照鏡嗎？")
        onboarding_title.setObjectName("settingTitle")
        onboarding_layout.addWidget(onboarding_title)
        onboarding_copy = _hint(
            "有人從身後靠近時，會在螢幕角落彈出一個小視窗，顯示鏡頭即時畫面。旁人也看得到這個畫面。"
        )
        onboarding_layout.addWidget(onboarding_copy)
        onboarding_actions = QHBoxLayout()
        onboarding_actions.setContentsMargins(0, 0, 0, 0)
        onboarding_actions.setSpacing(theme.D["space_8"])
        # Compact buttons at the right edge: stretched across the wide overview
        # page they read as three banners instead of one question.
        onboarding_actions.addStretch(1)
        self.mirror_onboarding_preview_button = QPushButton("預覽")
        self.mirror_onboarding_preview_button.setObjectName("secondaryButton")
        self.mirror_onboarding_preview_button.clicked.connect(self._preview_mirror)
        self.mirror_onboarding_preview_button.setMinimumWidth(theme.PRIMARY_BUTTON_MIN_WIDTH)
        onboarding_actions.addWidget(self.mirror_onboarding_preview_button)
        self.mirror_onboarding_decline_button = QPushButton("先不要")
        self.mirror_onboarding_decline_button.setObjectName("secondaryButton")
        self.mirror_onboarding_decline_button.clicked.connect(
            lambda: self._complete_mirror_onboarding(False)
        )
        self.mirror_onboarding_decline_button.setMinimumWidth(theme.PRIMARY_BUTTON_MIN_WIDTH)
        onboarding_actions.addWidget(self.mirror_onboarding_decline_button)
        self.mirror_onboarding_enable_button = QPushButton("開啟")
        self.mirror_onboarding_enable_button.setObjectName("primary")
        self.mirror_onboarding_enable_button.clicked.connect(
            lambda: self._complete_mirror_onboarding(True)
        )
        self.mirror_onboarding_enable_button.setMinimumWidth(theme.PRIMARY_BUTTON_MIN_WIDTH)
        onboarding_actions.addWidget(self.mirror_onboarding_enable_button)
        onboarding_layout.addLayout(onboarding_actions)
        self.mirror_onboarding_card.add_row(onboarding_content)
        self.mirror_onboarding_card.hide()
        # First-run question: on the page a new user lands on, above the picture.
        self._onboarding_holder = QWidget()
        holder_layout = QVBoxLayout(self._onboarding_holder)
        holder_layout.setContentsMargins(0, 0, 0, theme.D["space_12"])
        holder_layout.addWidget(self.mirror_onboarding_card)
        self._onboarding_holder.hide()
        self._monitor_layout.insertWidget(0, self._onboarding_holder)

        sections: dict[str, _SettingsCard] = {}

        def add_section(title: str, card: _SettingsCard) -> None:
            sections[title] = card

        discreet = _SettingsCard()
        self.discreet = Switch()
        self.discreet.setChecked(s.discreet)
        self.discreet.toggled.connect(self._discreet_changed)
        discreet.add_row(
            _setting_row(
                "低調模式",
                self.discreet,
                "偵測照常，只是不顯示畫面。隨時可從系統匣選單「關閉低調模式」",
            )
        )
        self.discreet_cue = _combo(_DISCREET_CUES, s.discreet_cue)
        self.discreet_cue.currentIndexChanged.connect(self._discreet_cue_changed)
        self.discreet_cue_row = discreet.add_row(
            _setting_row("提醒方式", self.discreet_cue, dependent=True)
        )
        self.discreet_corner = _combo(_CORNERS, s.discreet_corner)
        self.discreet_corner.currentIndexChanged.connect(
            lambda _: self._update(discreet_corner=str(self.discreet_corner.currentData()))
        )
        self.discreet_corner_row = discreet.add_row(
            _setting_row("小點位置", self.discreet_corner, dependent=True)
        )
        self.discreet_screen_mode = _combo(
            [("all", "全部螢幕"), ("primary", "主要螢幕"), ("selected", "自選")],
            s.discreet_screen_mode,
        )
        self.discreet_screen_mode.currentIndexChanged.connect(
            lambda _: self._update(
                discreet_screen_mode=str(self.discreet_screen_mode.currentData())
            )
        )
        self.discreet_screen_row = discreet.add_row(
            _setting_row("顯示螢幕", self.discreet_screen_mode, dependent=True)
        )
        self.discreet_screen_detail = QWidget()
        detail = QVBoxLayout(self.discreet_screen_detail)
        detail.setContentsMargins(
            theme.D["row_h_padding"] + theme.D["space_16"],
            0,
            theme.D["row_h_padding"],
            theme.D["row_v_padding"],
        )
        detail.setSpacing(theme.D["space_8"])
        self.screen_map = ScreenMap(self.screen_catalog)
        self.screen_map.screen_clicked.connect(self._screen_clicked)
        detail.addWidget(self.screen_map)
        screen_footer = QHBoxLayout()
        self.screen_selection_hint = _hint("")
        self.screen_selection_hint.setWordWrap(True)
        screen_footer.addWidget(self.screen_selection_hint, 1)
        self.identify_screens = QPushButton("顯示位置")
        self.identify_screens.setObjectName("secondaryButton")
        self.identify_screens.setFixedHeight(theme.D["control_height"])
        self.identify_screens.clicked.connect(
            lambda: self.on_preview_cue(True) if self.on_preview_cue else None
        )
        screen_footer.addWidget(self.identify_screens)
        detail.addLayout(screen_footer)
        self.offline_screens = QWidget()
        self.offline_screen_layout = FlowLayout(self.offline_screens)
        detail.addWidget(self.offline_screens)
        discreet.add_row(self.discreet_screen_detail)
        self.screen_catalog.changed.connect(self._refresh_screen_ui)
        add_section("低調模式", discreet)

        disguise = _SettingsCard()
        self.disguise = Switch()
        self.disguise.setChecked(s.disguise)
        self.disguise.toggled.connect(lambda value: self._update(disguise=bool(value)))
        self.disguise_row = disguise.add_row(
            _setting_row(
                "偽裝成系統狀態小工具",
                self.disguise,
                "名稱與圖示換成「系統狀態」，桌面只留一個顯示時間、CPU 與記憶體的小泡。"
                "會一併開啟低調模式，並由小泡的燈號取代角落小點或細線",
            )
        )
        self._legend_labels: dict[Status, QLabel] = {}
        legend = QWidget()
        legend_layout = QGridLayout(legend)
        legend_layout.setContentsMargins(0, 0, 0, 0)
        legend_layout.setHorizontalSpacing(theme.D["space_16"])
        legend_layout.setVerticalSpacing(theme.D["space_6"])
        for index, (status, text) in enumerate(_LED_LEGEND):
            entry = QWidget()
            entry_layout = QHBoxLayout(entry)
            entry_layout.setContentsMargins(0, 0, 0, 0)
            entry_layout.setSpacing(theme.D["space_8"])
            dot = QLabel()
            dot.setPixmap(theme.dot_pixmap(theme.BUBBLE_LED[status]))
            dot.setFixedSize(theme.D["dot"], theme.D["dot"])
            entry_layout.addWidget(dot)
            legend_label = QLabel(text)
            self._legend_labels[status] = legend_label
            entry_layout.addWidget(legend_label, 1)
            legend_layout.addWidget(entry, index // 2, index % 2)
        self.disguise_legend_row = disguise.add_row(
            _setting_row(
                "小泡左側的燈號就是提醒",
                legend,
                "旁人看起來只是系統負載的燈號，只有你知道它的意思",
                stacked=True,
            )
        )
        self.bubble_preview_button = QPushButton("預覽燈號")
        self.bubble_preview_button.setObjectName("secondaryButton")
        self.bubble_preview_button.setFixedHeight(theme.D["control_height"])
        self.bubble_preview_button.clicked.connect(self._run_bubble_preview)
        # A copy of the bubble right here: the real one may sit on another
        # screen, and a preview nobody sees reads as a button that does nothing.
        preview = QWidget()
        preview_layout = QHBoxLayout(preview)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(theme.D["space_12"])
        self.bubble_sample = StatusBubble(embedded_in=preview)
        self.bubble_sample.set_status(Status.CLEAR)
        self.bubble_sample.on_demo_step = self._show_demo_step
        preview_layout.addWidget(self.bubble_sample)
        preview_layout.addWidget(self.bubble_preview_button)
        preview_layout.addStretch(1)
        self.bubble_preview_row = disguise.add_row(
            _setting_row(
                "先看一遍燈號怎麼變",
                preview,
                "這裡與桌面上的小泡會一起依序亮橘、紅、灰，再回到綠燈",
                stacked=True,
            )
        )
        self.bubble_usage_row = disguise.add_row(
            _setting_row(
                "操作方式",
                QWidget(),
                "按一下展開詳細數據，按兩下短暫查看鏡頭畫面，右鍵開啟選單，可拖曳到任何位置",
            )
        )
        self.disguise_limit_row = disguise.add_row(
            _setting_row(
                "無法隱藏的部分",
                QWidget(),
                "攝影機的指示燈由硬體控制，程式無法關閉；"
                "開始功能表與已安裝的應用程式清單中仍是原本的名稱",
            )
        )
        add_section("偽裝", disguise)

        scenery = _SettingsCard()
        self.scenery = Switch()
        self.scenery.setChecked(s.scenery)
        self.scenery.toggled.connect(lambda value: self._update(scenery=bool(value)))
        self.scenery_row = scenery.add_row(
            _setting_row(
                "桌面佈景",
                self.scenery,
                "桌面放一塊小面板，後方每個人是一顆浮動的光球。不顯示鏡頭畫面，"
                "旁人看起來只是裝飾。會一併開啟低調模式",
            )
        )
        sample = QWidget()
        sample_layout = QHBoxLayout(sample)
        sample_layout.setContentsMargins(0, 0, 0, 0)
        sample_layout.setSpacing(theme.D["space_12"])
        self.scenery_sample = SceneryStrip(embedded_in=sample)
        self.scenery_sample.set_scene((), Status.CLEAR)
        sample_layout.addWidget(self.scenery_sample)
        self.scenery_preview_button = QPushButton("預覽")
        self.scenery_preview_button.setObjectName("secondaryButton")
        self.scenery_preview_button.setFixedHeight(theme.D["control_height"])
        self.scenery_preview_button.clicked.connect(self._run_scenery_preview)
        sample_layout.addWidget(self.scenery_preview_button, 0, Qt.AlignmentFlag.AlignBottom)
        sample_layout.addStretch(1)
        self.scenery_sample_row = scenery.add_row(
            _setting_row(
                "怎麼看這個畫面",
                sample,
                "底部中間的小燈是你。光球在左邊就是人在你左後方，越大、越靠近小燈就越近；"
                "灰色是遠處或還在確認，藍色是經過或靜止，橘色在你附近移動，紅色正朝你走來。"
                "暫停時整塊變暗",
                stacked=True,
            )
        )
        add_section("桌面佈景", scenery)

        detection = _SettingsCard()
        self.sensitivity = SegmentedControl(_SENSITIVITY, s.sensitivity)
        self._sensitivity_hint = _hint(_SENSITIVITY_HINT[s.sensitivity])
        sensitivity_box = QWidget()
        sensitivity_layout = QVBoxLayout(sensitivity_box)
        sensitivity_layout.setContentsMargins(0, 0, 0, 0)
        sensitivity_layout.setSpacing(theme.D["space_4"])
        sensitivity_layout.addWidget(self.sensitivity)
        sensitivity_layout.addWidget(self._sensitivity_hint)
        self.sensitivity.currentIndexChanged.connect(self._sensitivity_changed)
        detection.add_row(_setting_row("靈敏度", sensitivity_box, stacked=True))
        detection_more = _SettingsCard()
        self.far_passersby = Switch()
        self.far_passersby.setChecked(s.alert_far_passersby)
        self.far_passersby.toggled.connect(
            lambda value: self._update(alert_far_passersby=bool(value))
        )
        detection_more.add_row(
            _setting_row("遠處經過的人也提醒", self.far_passersby, "預設只標示，走近才提醒")
        )
        self.still = Stepper()
        self.still.setRange(0, 600)
        self.still.setSuffix(" 秒")
        self.still.setSpecialValueText("永不")
        self.still.setValue(round(s.stationary_mute_seconds))
        self.still.valueChanged.connect(
            lambda value: self._update(stationary_mute_seconds=float(value))
        )
        detection_more.add_row(
            _setting_row("靜止多久後不再提醒", self.still, "例如坐在你後面的同事")
        )
        self.camera = _CameraDropDown()
        # Full row width: at 132 px "Integrated Webcam" and the "not found"
        # message were both cut off.
        self.camera.setFixedHeight(theme.D["control_height"])
        self.camera.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.camera.setMinimumWidth(theme.D["dropdown_width"])
        self.camera.currentTextChanged.connect(self.camera.setToolTip)
        self.camera.addItem("讀取中…", None)
        self.camera.setEnabled(False)
        self.camera.activated.connect(self._camera_chosen)
        self.camera.popup_shown.connect(lambda: self._request_camera_list(show_loading=False))
        detection.add_row(
            _setting_row("攝影機", self.camera, "換攝影機後會自動重新連線", stacked=True)
        )
        self.camera_mode = _combo(_CAMERA_MODES, s.camera_mode)
        self.camera_mode.currentIndexChanged.connect(
            lambda _index: self._update(camera_mode=str(self.camera_mode.currentData()))
        )
        detection_more.add_row(
            _setting_row(
                "攝影機模式",
                self.camera_mode,
                "自動模式會先嘗試與視訊會議共用攝影機",
            )
        )
        camera_status_box = QWidget()
        camera_status_layout = QHBoxLayout(camera_status_box)
        camera_status_layout.setContentsMargins(0, 0, 0, 0)
        camera_status_layout.setSpacing(theme.D["space_8"])
        self.camera_status_dot = QLabel()
        self.camera_status_dot.setFixedSize(theme.D["dot"], theme.D["dot"])
        camera_status_layout.addWidget(self.camera_status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.camera_status = QLabel()
        self.camera_status.setObjectName("cameraStatus")
        self.camera_status.setWordWrap(True)
        self.camera_status.setMinimumWidth(0)
        self.camera_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        camera_status_layout.addWidget(self.camera_status, 1)
        self.copy_camera_diagnostics = QPushButton("複製診斷資訊")
        self.copy_camera_diagnostics.setObjectName("secondaryButton")
        self.copy_camera_diagnostics.setFixedHeight(theme.D["control_height"])
        self.copy_camera_diagnostics.setEnabled(False)
        self.copy_camera_diagnostics.clicked.connect(self._copy_camera_diagnostics)
        camera_status_layout.addWidget(self.copy_camera_diagnostics)
        detection.add_row(_setting_row("目前狀態", camera_status_box, stacked=True))
        self.set_camera_status("pending")
        self.auto_yield_camera = Switch()
        self.auto_yield_camera.setChecked(s.auto_yield_camera)
        self.auto_yield_camera.toggled.connect(
            lambda value: self._update(auto_yield_camera=bool(value))
        )
        detection_more.add_row(
            _setting_row(
                "開會時自動讓出攝影機",
                self.auto_yield_camera,
                "只有獨占攝影機時才會暫停監看",
            )
        )
        add_section("偵測", detection)
        add_section("偵測細節", detection_more)

        guard = _SettingsCard()
        self.away_guard = Switch()
        self.away_guard.setChecked(s.away_guard)
        self.away_guard.toggled.connect(self._away_guard_changed)
        self.away_guard_row = guard.add_row(
            _setting_row("離座看守", self.away_guard, _AWAY_GUARD_HINT)
        )
        self.away_guard_hint = _required_hint(self.away_guard_row)
        # Each privacy-relevant part is its own switch, off by default, and only
        # shown once the guard itself is on.
        self.away_guard_save = Switch()
        self.away_guard_save.setChecked(s.away_guard_save)
        self.away_guard_save.toggled.connect(
            lambda value: self._update(away_guard_save=bool(value))
        )
        self.away_guard_save_row = guard.add_row(
            _setting_row(
                "照片存到這台電腦",
                self.away_guard_save,
                "以你的 Windows 帳號加密。關閉時照片只留到程式結束，已存的檔案會刪除",
                dependent=True,
            )
        )
        self.away_guard_keep_days = _combo(
            [(str(days), f"{days} 天") for days in (1, 3, 7, 30)], str(s.away_guard_keep_days)
        )
        self.away_guard_keep_days.currentIndexChanged.connect(
            lambda _index: self._update(
                away_guard_keep_days=int(self.away_guard_keep_days.currentData())
            )
        )
        self.away_guard_keep_row = guard.add_row(
            _setting_row("保留天數", self.away_guard_keep_days, "到期自動刪除", dependent=True)
        )
        self.away_guard_when_locked = Switch()
        self.away_guard_when_locked.setChecked(s.away_guard_when_locked)
        self.away_guard_when_locked.toggled.connect(
            lambda value: self._update(away_guard_when_locked=bool(value))
        )
        self.away_guard_locked_row = guard.add_row(
            _setting_row(
                "鎖定電腦時也看守",
                self.away_guard_when_locked,
                "要防止別人趁你不在時偷用電腦，建議開啟，離開時按 Win+L",
                dependent=True,
            )
        )
        self.open_visits_button = QPushButton("查看離座紀錄")
        self.open_visits_button.setObjectName("secondaryButton")
        self.open_visits_button.setFixedHeight(theme.D["control_height"])
        self.open_visits_button.clicked.connect(
            lambda: self.on_open_visits() if self.on_open_visits else None
        )
        self.away_guard_detail_row = guard.add_row(
            _setting_row("離座紀錄", self.open_visits_button, dependent=True)
        )
        add_section("離座看守", guard)

        yourself = _SettingsCard()
        self.exclude_self = Switch()
        self.exclude_self.setChecked(s.exclude_self)
        self.exclude_self.toggled.connect(lambda value: self._update(exclude_self=bool(value)))
        yourself.add_row(
            _setting_row(
                "排除坐在鏡頭前的自己",
                self.exclude_self,
                "關閉後無法判斷你是否在座位，離座看守與離座時自動動作不會運作",
            )
        )
        self.recalibrate = QPushButton("重新辨識")
        self.recalibrate.setObjectName("secondaryButton")
        self.recalibrate.setFixedHeight(theme.D["control_height"])
        self.recalibrate.setToolTip(
            "坐回平常位置後按下，約 1.5 秒後自動框出你的位置。也可以直接點預覽畫面中的自己。"
        )
        self.recalibrate.clicked.connect(lambda: self._update(self_zone=None))
        yourself.add_row(_setting_row("座位", self.recalibrate, "認錯時，直接點畫面中的你"))
        add_section("你自己", yourself)

        alerts = _SettingsCard()
        self.show_mirror = Switch()
        self.show_mirror.setChecked(s.show_mirror)
        self.show_mirror.toggled.connect(self._show_mirror_changed)
        self.show_mirror_caption = _hint(
            "有人從身後靠近時，在所選螢幕的角落顯示鏡頭畫面；旁人也看得到。"
        )
        self.show_mirror_caption.setStyleSheet(
            f"font-size: {theme.FONT_SIZES['caption']}px; color: {theme.TEXT_3};"
        )
        self.show_mirror_notice = _hint("低調模式開啟中")
        self.show_mirror_row = alerts.add_row(
            _setting_row(
                "彈出後照鏡",
                self.show_mirror,
                self.show_mirror_caption,
                notice=self.show_mirror_notice,
            )
        )
        self.mirror_screen_combo = DropDown()
        self.mirror_screen_combo.setFixedHeight(theme.D["control_height"])
        self.mirror_screen_combo.setMinimumWidth(theme.D["dropdown_width"])
        self.mirror_screen_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.mirror_screen_combo.setLabelDrawingMode(QComboBox.LabelDrawingMode.UseDelegate)
        self.mirror_screen_row = alerts.add_row(
            _setting_row("螢幕", self.mirror_screen_combo, dependent=True)
        )
        self._refresh_mirror_screen_ui()
        self.screen_catalog.changed.connect(self._refresh_mirror_screen_ui)
        self.mirror_screen_combo.currentIndexChanged.connect(
            lambda _: self._update(mirror_screen=self.mirror_screen_combo.currentData())
        )
        self.corner_combo = _combo(_CORNERS, s.mirror_corner)
        self.corner_combo.setAccessibleName("位置")
        self.corner_combo.currentIndexChanged.connect(
            lambda _: self._update(mirror_corner=str(self.corner_combo.currentData()))
        )
        corner_controls = QWidget()
        corner_controls_layout = QHBoxLayout(corner_controls)
        corner_controls_layout.setContentsMargins(0, 0, 0, 0)
        corner_controls_layout.setSpacing(theme.D["space_8"])
        corner_controls_layout.addWidget(self.corner_combo)
        self.mirror_preview_button = QPushButton("預覽")
        self.mirror_preview_button.setObjectName("secondaryButton")
        self.mirror_preview_button.setFixedHeight(theme.D["control_height"])
        self.mirror_preview_button.clicked.connect(self._preview_mirror)
        corner_controls_layout.addWidget(self.mirror_preview_button)
        self.corner_row = alerts.add_row(_setting_row("位置", corner_controls, dependent=True))
        self._set_dependency(self.mirror_screen_row, s.show_mirror)
        self._set_dependency(self.corner_row, s.show_mirror)
        self.edge_flash = Switch()
        self.edge_flash.setChecked(s.edge_flash)
        self.edge_flash.toggled.connect(lambda value: self._update(edge_flash=bool(value)))
        self.edge_flash_row = alerts.add_row(
            _setting_row("螢幕邊緣閃光", self.edge_flash, "低調模式開啟中")
        )
        self.edge_flash_notice = _required_hint(self.edge_flash_row)
        self.sound = Switch()
        self.sound.setChecked(s.sound)
        self.sound.toggled.connect(lambda value: self._update(sound=bool(value)))
        self.sound_row = alerts.add_row(_setting_row("提示音", self.sound, "低調模式開啟中"))
        self.sound_notice = _required_hint(self.sound_row)
        add_section("提醒方式", alerts)
        evade = _SettingsCard()
        self.action = _combo(_ACTIONS, s.action)
        self.action.currentIndexChanged.connect(self._action_changed)
        self.cover_app = DropDown()
        # Stacked row, full width: beside a 132 px picker and its refresh button
        # the hint was squeezed into three lines with a one-character last line.
        self.cover_app.setFixedHeight(theme.D["control_height"])
        self.cover_app.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cover_app.setMinimumWidth(theme.D["dropdown_width"])
        self.cover_app.activated.connect(self._cover_app_chosen)
        self.cover_app.currentIndexChanged.connect(self._sync_cover_tooltip)
        self.refresh_cover_apps = IconButton("refresh", "重新整理", size=theme.D["control_height"])
        self.refresh_cover_apps.clicked.connect(self.reload_apps)
        cover_picker = QWidget()
        cover_layout = QHBoxLayout(cover_picker)
        cover_layout.setContentsMargins(0, 0, 0, 0)
        cover_layout.setSpacing(theme.D["space_8"])
        cover_layout.addWidget(self.cover_app)
        cover_layout.addWidget(self.refresh_cover_apps)
        self.cover_app_row = evade.add_row(
            _setting_row("掩護視窗", cover_picker, "先切到此程式，再執行下面的動作", stacked=True)
        )
        evade.add_row(_setting_row("同時執行", self.action, "有人靠近到你身後並停留片刻時自動執行"))
        self.target_app = DropDown()
        self.target_app.setFixedHeight(theme.D["control_height"])
        self.target_app.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.target_app.setMinimumWidth(theme.D["dropdown_width"])
        self.target_app.activated.connect(self._target_app_chosen)
        self.refresh_apps = IconButton("refresh", "重新整理", size=theme.D["control_height"])
        self.refresh_apps.clicked.connect(self.reload_apps)
        picker = QWidget()
        picker_row = QHBoxLayout(picker)
        picker_row.setContentsMargins(0, 0, 0, 0)
        picker_row.setSpacing(theme.D["space_8"])
        picker_row.addWidget(self.target_app)
        picker_row.addWidget(self.refresh_apps)
        target_block = QWidget()
        target_layout = QVBoxLayout(target_block)
        target_layout.setContentsMargins(0, 0, 0, 0)
        target_layout.setSpacing(theme.D["space_8"])
        self.target_chips = QWidget()
        self.target_chip_layout = FlowLayout(self.target_chips)
        self.target_app_chips: list[AppChip] = []
        target_layout.addWidget(self.target_chips)
        target_layout.addWidget(picker)
        self.target_app_row = evade.add_row(
            _setting_row("目標程式", target_block, dependent=True, stacked=True)
        )
        self.reload_apps()
        self.restore_after_alert = Switch()
        self.restore_after_alert.setChecked(s.restore_after_alert)
        self.restore_after_alert.toggled.connect(
            lambda value: self._update(restore_after_alert=bool(value))
        )
        self.restore_after_alert_row = evade.add_row(
            _setting_row("警示結束後還原視窗", self.restore_after_alert, dependent=True)
        )
        self._sync_target_rows()
        add_section("閃避", evade)

        away = _SettingsCard()
        self.away_action = _combo(_AWAY_ACTIONS, s.away_action)
        self.away_action.currentIndexChanged.connect(self._away_action_changed)
        away.add_row(_setting_row("離座後", self.away_action))
        self.away_minutes = Stepper()
        self.away_minutes.setRange(1, 60)
        self.away_minutes.setSuffix(" 分")
        self.away_minutes.setValue(s.away_minutes)
        self.away_minutes.valueChanged.connect(lambda value: self._update(away_minutes=int(value)))
        self.away_minutes_row = away.add_row(
            _setting_row("等待時間", self.away_minutes, dependent=True)
        )
        self._set_dependency(self.away_minutes_row, s.away_action != "none")
        add_section("離座時自動動作", away)
        self._sync_target_rows()

        known = _SettingsCard()
        self.unknown_level = _combo(_UNKNOWN_LEVELS, s.unknown_level)
        self.unknown_level.currentIndexChanged.connect(
            lambda _: self._update(unknown_level=str(self.unknown_level.currentData()))
        )
        known.add_row(_setting_row("沒標記過的人", self.unknown_level))
        self.people_editor: PeopleEditor | None = None
        if self._people is not None:
            self.people_editor = PeopleEditor(self._people, self._people_changed)
            people_wrap = QWidget()
            people_wrap.setObjectName("peopleEditorContainer")
            people_layout = QVBoxLayout(people_wrap)
            people_layout.setContentsMargins(
                theme.D["row_h_padding"],
                theme.D["row_v_padding"],
                theme.D["row_h_padding"],
                theme.D["row_v_padding"],
            )
            people_layout.addWidget(self.people_editor)
            known.add_row(people_wrap)
        add_section("認得的人", known)

        general = _SettingsCard()
        if self._autostart is not None:
            get_autostart, _ = self._autostart
            self.autostart = Switch()
            self.autostart.setChecked(get_autostart())
            self.autostart.toggled.connect(self._toggle_autostart)
            general.add_row(_setting_row("開機自動啟動", self.autostart))
            add_section("一般", general)
        self.replay_tour_button = QPushButton("再看一次")
        self.replay_tour_button.setObjectName("secondaryButton")
        self.replay_tour_button.setFixedHeight(theme.D["control_height"])
        self.replay_tour_button.clicked.connect(self.start_tour)
        self.replay_tour_row = general.add_row(
            _setting_row("新手教學", self.replay_tour_button, "一分鐘帶你看過主要功能")
        )
        add_section("一般", general)
        shortcuts = _SettingsCard()
        system = _SettingsCard()
        self.hotkey = QKeySequenceEdit(QKeySequence(s.mirror_hotkey))
        self.hotkey.setObjectName("hotkeyEdit")
        self.hotkey.setFixedSize(theme.D["dropdown_width"], theme.D["control_height"])
        self.hotkey.setMaximumSequenceLength(1)
        self.hotkey.setClearButtonEnabled(False)
        self.hotkey.editingFinished.connect(self._hotkey_edited)
        self.hotkey.setAccessibleName("小鏡子快捷鍵")
        self.hotkey_hint = _hint("")
        self.hotkey_hint.hide()
        hotkey_block = QWidget()
        hotkey_layout = QVBoxLayout(hotkey_block)
        hotkey_layout.setContentsMargins(0, 0, 0, 0)
        hotkey_layout.setSpacing(theme.D["space_4"])
        hotkey_layout.addWidget(self.hotkey)
        hotkey_layout.addWidget(self.hotkey_hint)
        self.small_mirror_row = shortcuts.add_row(
            _setting_row("小鏡子快捷鍵", hotkey_block, "低調模式開啟中")
        )
        self.small_mirror_notice = _required_hint(self.small_mirror_row)
        self.discreet_disabled_rows = (
            (self.show_mirror_row, self.show_mirror_notice),
            (self.edge_flash_row, self.edge_flash_notice),
            (self.sound_row, self.sound_notice),
            (self.small_mirror_row, self.small_mirror_notice),
        )
        self.hide_hotkey = QKeySequenceEdit(QKeySequence(s.hide_hotkey))
        self.hide_hotkey.setObjectName("hotkeyEdit")
        self.hide_hotkey.setFixedSize(theme.D["dropdown_width"], theme.D["control_height"])
        self.hide_hotkey.setMaximumSequenceLength(1)
        self.hide_hotkey.setClearButtonEnabled(True)
        self.hide_hotkey.editingFinished.connect(self._hide_hotkey_edited)
        self.hide_hotkey.setAccessibleName("隱藏視窗快捷鍵")
        # Hints sit under the title, as on every other row, not under the editor
        # where the narrow right column wrapped them into stubs.
        self.hide_hotkey_hint = _hint("按一下縮小目標程式，再按一下還原")
        shortcuts.add_row(_setting_row("隱藏視窗快捷鍵", self.hide_hotkey, self.hide_hotkey_hint))
        self.hide_hotkey_style = _combo(_HIDE_HOTKEY_STYLES, s.hide_hotkey_style)
        self.hide_hotkey_style.currentIndexChanged.connect(self._hide_hotkey_style_changed)
        shortcuts.add_row(_setting_row("快捷鍵動作", self.hide_hotkey_style))
        self.mark_false_hotkey = QKeySequenceEdit(QKeySequence(s.mark_false_hotkey))
        self.mark_real_hotkey = QKeySequenceEdit(QKeySequence(s.mark_real_hotkey))
        self._mark_hotkey_controls = {
            "false_alarm": (
                self.mark_false_hotkey,
                "mark_false_hotkey",
                "剛才的警示是誤報（需開啟診斷記錄）",
            ),
            "real": (
                self.mark_real_hotkey,
                "mark_real_hotkey",
                "剛才的警示是真的（需開啟診斷記錄）",
            ),
        }
        self._mark_hotkey_hints: dict[str, QLabel] = {}
        for kind, (mark_editor, _field, description) in self._mark_hotkey_controls.items():
            mark_editor.setObjectName("hotkeyEdit")
            mark_editor.setFixedSize(theme.D["dropdown_width"], theme.D["control_height"])
            mark_editor.setMaximumSequenceLength(1)
            mark_editor.setClearButtonEnabled(True)
            mark_editor.editingFinished.connect(lambda kind=kind: self._mark_hotkey_edited(kind))
            hint = _hint(description)
            self._mark_hotkey_hints[kind] = hint
            title = "誤報標記快捷鍵" if kind == "false_alarm" else "真實標記快捷鍵"
            mark_editor.setAccessibleName(title)
            shortcuts.add_row(_setting_row(title, mark_editor, hint))
        for shortcut_editor in (
            self.hotkey,
            self.hide_hotkey,
            self.mark_false_hotkey,
            self.mark_real_hotkey,
        ):
            line_edit = shortcut_editor.findChild(QLineEdit)
            if line_edit is not None:
                line_edit.setPlaceholderText("按下快捷鍵")
        self._set_hide_hotkey_hint()
        self._sync_target_rows()
        self.pause_when_locked = Switch()
        self.pause_when_locked.setChecked(s.pause_when_locked)
        self.pause_when_locked.toggled.connect(
            lambda value: self._update(pause_when_locked=bool(value))
        )
        self.pause_when_locked_row = system.add_row(
            _setting_row("電腦鎖定時暫停", self.pause_when_locked, "已開啟「鎖定電腦時也看守」")
        )
        self.pause_when_locked_notice = _required_hint(self.pause_when_locked_row)
        self.diagnostics = Switch()
        self.diagnostics.setChecked(s.diagnostics)
        self.diagnostics.toggled.connect(self._diagnostics_changed)
        system.add_row(_setting_row("診斷記錄", self.diagnostics, "只記錄框與判定，不存影像"))
        self.open_diagnostics = QPushButton("開啟")
        self.open_diagnostics.setObjectName("textButton")
        self.open_diagnostics.setAccessibleName("開啟記錄資料夾")
        self.open_diagnostics.clicked.connect(
            lambda: self.on_open_diagnostics() if self.on_open_diagnostics else None
        )
        # A titled row: an empty title left a lone marker floating at the left.
        self.open_diagnostics_row = system.add_row(
            _setting_row("記錄資料夾", self.open_diagnostics, dependent=True)
        )
        self._set_dependency(self.open_diagnostics_row, s.diagnostics)
        self.update_check = Switch()
        self.update_check.setChecked(s.update_check_enabled)
        self.update_check.setAccessibleName("自動檢查更新")
        self.update_check_row = system.add_row(
            _setting_row("自動檢查更新", self.update_check, "每天最多查一次 GitHub，只送出版本號")
        )
        self.update_status_label = _hint("")
        self.skip_update_button = QPushButton("略過")
        self.skip_update_button.setObjectName("textButton")
        self.skip_update_button.setStyleSheet(f"font-size: {theme.FONT_SIZES['caption']}px;")
        self.skip_update_button.clicked.connect(
            lambda: self.on_skip_update() if self.on_skip_update else None
        )
        self.check_updates_button = QPushButton("立即檢查")
        self.check_updates_button.setObjectName("textButton")
        self.check_updates_button.clicked.connect(self._check_updates_clicked)
        self.update_check.toggled.connect(self._update_check_changed)
        self.check_updates_row = QWidget()
        self.check_updates_row.setObjectName("settingRow")
        status_layout = QHBoxLayout(self.check_updates_row)
        status_layout.setContentsMargins(
            theme.D["row_h_padding"],
            theme.D["row_v_padding"],
            theme.D["row_h_padding"],
            theme.D["row_v_padding"],
        )
        status_layout.setSpacing(theme.D["space_8"])
        status_layout.addWidget(self.update_status_label, 1)
        status_layout.addWidget(self.skip_update_button)
        status_layout.addWidget(self.check_updates_button)
        system.add_row(self.check_updates_row)
        self.refresh_update_status()
        add_section("快捷鍵", shortcuts)
        add_section("系統", system)

        schedule = _SettingsCard()
        self.schedule_enabled = Switch()
        self.schedule_enabled.setChecked(s.schedule_enabled)
        self.schedule_enabled.toggled.connect(self._schedule_enabled_changed)
        schedule.add_row(_setting_row("啟用監看時段", self.schedule_enabled))
        self.schedule_start = QTimeEdit(QTime.fromString(s.schedule_start, "HH:mm"))
        self.schedule_end = QTimeEdit(QTime.fromString(s.schedule_end, "HH:mm"))
        for editor, name in (
            (self.schedule_start, "開始時間"),
            (self.schedule_end, "結束時間"),
        ):
            editor.setDisplayFormat("HH:mm")
            editor.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            editor.setAlignment(Qt.AlignmentFlag.AlignCenter)
            editor.setFixedSize(theme.D["schedule_time_width"], theme.D["control_height"])
            editor.setAccessibleName(name)
            editor.setStyleSheet(
                f"QTimeEdit {{ background: {theme.RAISED}; border: 1px solid {theme.BORDER};"
                f" border-radius: {theme.RADIUS['control']}px; padding: 0 8px; }}"
                "QTimeEdit:focus[keyboardFocus='true'] {"
                f" border: {theme.D['focus_width']}px solid {theme.ACCENT}; }}"
            )
            editor.timeChanged.connect(self._schedule_time_changed)
        time_fields = QWidget()
        time_layout = QHBoxLayout(time_fields)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(theme.D["space_8"])
        time_layout.addWidget(self.schedule_start)
        time_layout.addWidget(QLabel("至"))
        time_layout.addWidget(self.schedule_end)
        self.schedule_fields_row = schedule.add_row(
            _setting_row("時間", time_fields, dependent=True, stacked=True)
        )
        weekday_box = QWidget()
        weekday_layout = QHBoxLayout(weekday_box)
        weekday_layout.setContentsMargins(0, 0, 0, 0)
        weekday_layout.setSpacing(theme.D["weekday_gap"])
        self.schedule_day_buttons: list[QPushButton] = []
        for day, label in enumerate(_WEEKDAYS):
            button = QPushButton(label)
            button.setObjectName("weekdayChip")
            button.setCheckable(True)
            button.setChecked(day in s.schedule_days)
            button.setFixedSize(theme.D["weekday_size"], theme.D["weekday_size"])
            button.setAccessibleName(f"星期{label}")
            button.setStyleSheet(
                f"QPushButton {{ min-height: 0; padding: 0; border: 1px solid {theme.BORDER};"
                f" background: {theme.RAISED}; border-radius: {theme.RADIUS['chip']}px;"
                f" color: {theme.TEXT_2}; }}"
                f"QPushButton:checked {{ background: {theme.SELECTION}; border-color:"
                f" {theme.ACCENT}; color: {theme.TEXT}; }}"
                "QPushButton:focus[keyboardFocus='true'] {"
                f" border: {theme.D['focus_width']}px solid {theme.ACCENT}; }}"
            )
            button.clicked.connect(self._schedule_days_changed)
            weekday_layout.addWidget(button)
            self.schedule_day_buttons.append(button)
        self.schedule_days_row = schedule.add_row(
            _setting_row("星期", weekday_box, dependent=True, stacked=True)
        )
        self._set_dependency(self.schedule_fields_row, s.schedule_enabled)
        self._set_dependency(self.schedule_days_row, s.schedule_enabled)
        add_section("監看時段", schedule)

        footer = QWidget()
        footer.setObjectName("privacyFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, theme.D["space_24"], 0, 0)
        footer_layout.setSpacing(theme.D["space_8"])
        lock = QLabel()
        lock.setPixmap(
            theme.glyph_icon("lock", theme.TEXT_3, theme.D["space_14"]).pixmap(
                theme.D["space_14"], theme.D["space_14"]
            )
        )
        lock.setFixedSize(theme.D["space_14"], theme.D["space_14"])
        footer_layout.addWidget(lock, 0, Qt.AlignmentFlag.AlignTop)
        footer_copy = QVBoxLayout()
        footer_copy.setContentsMargins(0, 0, 0, 0)
        footer_copy.setSpacing(theme.D["space_4"])
        self.privacy_label = _hint("影像只在記憶體中處理，不錄影、不存檔。")
        footer_copy.addWidget(self.privacy_label)
        self.version_label = _hint(f"版本 {self._display_version}")
        footer_copy.addWidget(self.version_label)
        footer_layout.addLayout(footer_copy, 1)

        self._wheel_guard: SettingsWheelGuard | None = None
        for key, title, _glyph, lead, names in _PAGES[1:]:
            self._add_page(
                key,
                self._settings_page(
                    key,
                    title,
                    lead,
                    [(name, sections[name]) for name in names if name in sections],
                    footer=footer if key == "system" else None,
                ),
            )

    def _settings_page(
        self,
        key: str,
        title: str,
        lead: str,
        cards: list[tuple[str, _SettingsCard]],
        *,
        footer: QWidget | None,
    ) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("settingsContent")
        content.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        outer = QHBoxLayout(content)
        outer.setContentsMargins(
            theme.D["page_h_padding"],
            theme.D["main_v_padding"],
            theme.D["page_h_padding"],
            theme.D["space_24"],
        )
        outer.setSpacing(0)
        column = QWidget()
        column.setMaximumWidth(theme.D["page_max_width"])
        form = QVBoxLayout(column)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(0)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        heading.setFixedHeight(theme.D["toolbar_height"])
        form.addWidget(heading)
        lead_label = QLabel(lead)
        lead_label.setObjectName("pageLead")
        lead_label.setWordWrap(True)
        form.addWidget(lead_label)
        for index, (name, card) in enumerate(cards):
            form.addSpacing(theme.D["space_20"] if index == 0 else theme.D["section_gap"])
            form.addWidget(_section(name))
            form.addSpacing(theme.D["space_8"])
            form.addWidget(card)
        form.addStretch(1)
        if footer is not None:
            form.addWidget(footer)
        outer.addWidget(column, 100)
        outer.addStretch(1)
        scroll.setWidget(content)
        if self._wheel_guard is None:
            self._wheel_guard = SettingsWheelGuard(content, scroll)
            self._wheel_guard.setParent(self)  # lives as long as the window, not one page
        else:
            self._wheel_guard.add_page(content, scroll)
        self._page_scrolls[key] = scroll
        self._page_columns.append(column)
        return scroll

    def _apply_tab_order(self) -> None:
        """Keyboard order follows what each page shows, not creation order.

        Two cards on one page are built interleaved, so creation order would
        jump between them. Runs once the pages are inside the window: Qt only
        chains widgets that already share one.
        """

        for column in self._page_columns:
            previous: QWidget | None = None
            for widget in _layout_order(column):
                if widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.focusProxy() is None:
                    if previous is not None:
                        QWidget.setTabOrder(previous, widget)
                    previous = widget

    # ------------------------------------------------------------------ tour
    def _tour_steps(self) -> list[TourStep]:
        """The first-run walk-through: what a new user needs, in the order they need it."""

        def card_of(row: QWidget) -> Callable[[], QWidget | None]:
            return lambda: row.parentWidget()

        return [
            TourStep(
                "歡迎使用 Desk Sentry",
                "它用攝影機幫你看著身後，有人靠近時提醒你。影像只在這台電腦上處理，"
                "不錄影、不上傳。接下來用一分鐘帶你看一遍。",
                page="overview",
            ),
            TourStep(
                "這裡會顯示你身後的畫面",
                "現在是示意圖，教學結束才會換成鏡頭畫面。被框起來、標示「你」的就是你；"
                "認錯人的時候，直接點一下畫面中的自己。",
                page="overview",
                target=lambda: self.mirror,
            ),
            TourStep(
                "這裡看目前的狀態",
                "綠色是後方淨空，藍色是有人但不用提醒，橘色是後方有人，紅色是有人正朝你走來。"
                "按一下可以暫停，暫停時會放開攝影機。",
                page="overview",
                target=lambda: self.arm_button,
            ),
            TourStep(
                "選擇要怎麼提醒你",
                "彈出後照鏡、螢幕邊緣閃光、提示音可以各自開關。"
                "彈出的畫面旁人也看得到，所以預設是關的。",
                page="alerts",
                target=card_of(self.show_mirror_row),
            ),
            TourStep(
                "調整多遠算靠近",
                "覺得太常提醒就調低，漏掉了就調高。要換攝影機也在這一頁。",
                page="detection",
                target=lambda: self.sensitivity,
            ),
            TourStep(
                "不想讓旁人看出來的時候",
                "低調模式不顯示任何畫面。再往下還有「偽裝」和「桌面佈景」，"
                "可以把程式換成不起眼的小工具。",
                page="privacy",
                target=card_of(self.discreet_cue_row),
            ),
            TourStep(
                "關掉視窗，它會繼續看守",
                "程式會留在工作列右下角的通知區，右鍵圖示可以暫停或結束。"
                "想再看一次這段教學，到「系統」頁按「再看一次」。",
                page="overview",
                target=lambda: self._nav,
            ),
        ]

    @property
    def tour_running(self) -> bool:
        tour = getattr(self, "tour", None)
        return tour is not None and tour.running

    def start_tour(self) -> None:
        if self.tour.running:
            return
        self._snapshot_during_tour = None
        self._status_before_tour = self._last_status
        self.tour.start()
        # The live picture is swapped for a drawn one until the tour is over.
        sample = sample_snapshot()
        self._last_tracks = ()
        self._render_status(sample)
        self.mirror.set_snapshot(sample)

    def _tour_ended(self, completed: bool) -> None:
        self.show_page("overview")
        held, self._snapshot_during_tour = self._snapshot_during_tour, None
        self.show_snapshot(held if held is not None else Snapshot(self._status_before_tour))
        if not self._settings.tour_done:
            self._update(tour_done=True)
        if self.on_tour_finished is not None:
            self.on_tour_finished(completed)

    # ------------------------------------------------------------ navigation
    @property
    def current_page(self) -> str:
        return self._page_keys[self._pages.currentIndex()]

    def show_page(self, key: str) -> None:
        changed = self._pages.currentIndex() != self._page_keys.index(key)
        self._pages.setCurrentIndex(self._page_keys.index(key))
        self.nav_buttons[key].setChecked(True)
        if changed and self.on_page_changed is not None:
            self.on_page_changed(key)

    def page_root(self, key: str | None = None) -> QWidget:
        """The focusable background of a page (the current one by default)."""

        key = key or self.current_page
        scroll = self._page_scrolls.get(key)
        content = scroll.widget() if scroll is not None else None
        return content if content is not None else self._main

    def page_of(self, widget: QWidget) -> str | None:
        """The page a control lives on, or None when it is not on any page."""

        cursor: QWidget | None = widget
        while cursor is not None:
            index = self._pages.indexOf(cursor)
            if index >= 0:
                return self._page_keys[index]
            cursor = cursor.parentWidget()
        return None

    def reveal(self, widget: QWidget) -> None:
        """Open the page a control is on and scroll it into view."""

        key = self.page_of(widget)
        if key is None:
            return
        self.show_page(key)
        scroll = self._page_scrolls.get(key)
        if scroll is not None:
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            scroll.ensureWidgetVisible(widget)

    def settings_scroll(self, key: str | None = None) -> QScrollArea:
        """The scroll area of a settings page (the current one by default)."""

        key = key or self.current_page
        return self._page_scrolls.get(key) or self._page_scrolls["alerts"]

    @property
    def disguised(self) -> bool:
        return self._settings.discreet and self._settings.disguise

    # ---------------------------------------------------------- responsive UI
    def _sync_responsive_layout(self, *, force: bool = False) -> None:
        # The rail keeps only its icons in a narrow window, and always while
        # disguised: page names such as 「偵測」 would give the program away.
        narrow = self.width() < theme.D["nav_collapse_width"] or self.disguised
        if not force and narrow == self._narrow:
            return
        self._narrow = narrow
        self._nav.setFixedWidth(theme.D["nav_rail_width" if narrow else "nav_width"])
        self._toolbar_title.setVisible(not narrow)
        for button in self.nav_buttons.values():
            label = str(button.property("navLabel"))
            button.setText("" if narrow else label)
            button.setToolTip(label if narrow and not self.disguised else "")

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, "_nav"):
            self._sync_responsive_layout()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        # Focus rests on the page itself, never on a control a stray key edits.
        self.page_root().setFocus(Qt.FocusReason.OtherFocusReason)
        self._sync_mirror_onboarding_visibility()

    # ---------------------------------------------------------------- state
    @property
    def settings(self) -> Settings:
        return self._settings

    def _update(self, **changes: object) -> None:
        preview = any(
            getattr(self._settings, key) != value
            for key, value in changes.items()
            if key
            in ("discreet_cue", "discreet_corner", "discreet_screen_mode", "discreet_screens")
        )
        # Away detection only exists relative to the user's own seat: switching
        # an away feature on without it used to do nothing, silently.
        if changes.get("away_guard") is True or changes.get("away_action", "none") != "none":
            changes = {**changes, "exclude_self": True}
        # The disguise is a layer on discreet mode: switching it on brings
        # discreet mode with it, and leaving discreet mode drops the disguise.
        if changes.get("disguise") is True or changes.get("scenery") is True:
            changes = {**changes, "discreet": True}
        elif changes.get("discreet") is False:
            changes = {**changes, "disguise": False, "scenery": False}
        previous_screen = self._settings.mirror_screen
        self._settings = replace(self._settings, **changes).normalized()  # type: ignore[arg-type]
        if "show_mirror" in changes:
            self.show_mirror.setChecked(self._settings.show_mirror)
        if "mirror_screen" in changes:
            self._refresh_mirror_screen_ui()
        self._sync_discreet_ui()
        self._sync_mirror_onboarding_visibility()
        self._sync_away_guard_ui()
        if hasattr(self, "update_status_label"):
            self.refresh_update_status()
        self._on_settings(self._settings)
        if self._settings.mirror_screen != previous_screen:
            self.mirror_screen_changed.emit()
        if preview and self._settings.discreet and self.on_preview_cue is not None:
            self.on_preview_cue(False)

    @staticmethod
    def _default_camera_lister() -> list[object]:
        from desk_sentry.camera_shared import list_cameras

        return list(list_cameras())

    def _request_camera_list(self, *, show_loading: bool = True) -> None:
        self._camera_retry_timer.stop()
        self._camera_list_generation += 1
        generation = self._camera_list_generation
        if show_loading:
            self.camera.blockSignals(True)
            self.camera.clear()
            self.camera.addItem("讀取中…", None)
            self.camera.setEnabled(False)
            self.camera.blockSignals(False)

        def load_cameras() -> None:
            try:
                cameras = list(self._list_cameras())
            except Exception:
                cameras = []
            with suppress(RuntimeError):
                self._camera_list_ready.emit(generation, cameras)

        Thread(target=load_cameras, name="camera-list", daemon=True).start()

    def _apply_camera_list(self, generation: int, cameras: object) -> None:
        if generation != self._camera_list_generation:
            return
        entries: list[tuple[int, str, str]] = []
        if isinstance(cameras, list):
            for position, camera in enumerate(cameras):
                name = str(getattr(camera, "name", "") or "").strip()
                if not name:
                    continue
                try:
                    index = int(getattr(camera, "index", position))
                except (TypeError, ValueError):
                    index = position
                camera_id = str(getattr(camera, "id", "") or "")
                entries.append((index, camera_id, name))

        stored_id = self._settings.camera_id
        stored_name = self._settings.camera_name
        self.camera.blockSignals(True)
        self.camera.clear()
        if not entries:
            if stored_id or stored_name:
                offline_name = stored_name or "選擇的攝影機"
                self.camera.addItem(
                    f"{offline_name}（未連接）",
                    (self._settings.camera_index, stored_id, stored_name),
                )
            else:
                self.camera.addItem("找不到攝影機（點開重新搜尋）", None)
            self.camera.setEnabled(True)
            self.camera.blockSignals(False)
            self.camera.setToolTip(self.camera.currentText())
            self._camera_retry_timer.start()
            return

        name_counts: dict[str, int] = {}
        for _index, _camera_id, name in entries:
            name_counts[name] = name_counts.get(name, 0) + 1

        matched_entry = -1
        if stored_id:
            stored_id_key = stored_id.casefold()
            matched_entry = next(
                (
                    i
                    for i, (_index, camera_id, _name) in enumerate(entries)
                    if camera_id.casefold() == stored_id_key
                ),
                -1,
            )
        if matched_entry < 0 and stored_name:
            matches = [
                (i, abs(index - self._settings.camera_index))
                for i, (index, _camera_id, name) in enumerate(entries)
                if name == stored_name
            ]
            if matches:
                matched_entry = min(matches, key=lambda match: (match[1], match[0]))[0]
        if matched_entry < 0 and not stored_id and not stored_name:
            matched_entry = next(
                (
                    i
                    for i, (index, _camera_id, _name) in enumerate(entries)
                    if index == self._settings.camera_index
                ),
                -1,
            )

        offline = bool(stored_id or stored_name) and matched_entry < 0
        if offline:
            offline_name = stored_name or "選擇的攝影機"
            self.camera.addItem(
                f"{offline_name}（未連接）",
                (self._settings.camera_index, stored_id, stored_name),
            )

        occurrences: dict[str, int] = {}
        for index, camera_id, name in entries:
            occurrences[name] = occurrences.get(name, 0) + 1
            ordinal = occurrences[name]
            label = f"{name} ({ordinal})" if name_counts[name] > 1 and ordinal > 1 else name
            self.camera.addItem(label, (index, camera_id, name))

        selected = 0 if offline else matched_entry
        auto_select = not stored_id and not stored_name and selected < 0
        if auto_select:
            selected = 0
        elif not offline:
            selected = max(0, selected)
        self.camera.setCurrentIndex(selected)
        self.camera.setEnabled(True)
        self.camera.blockSignals(False)
        self.camera.setToolTip(self.camera.currentText())

        if auto_select:
            camera_index, camera_id, camera_name = self.camera.itemData(selected)
            self._update(
                camera_index=int(camera_index),
                camera_id=str(camera_id),
                camera_name=str(camera_name),
            )

    def _camera_chosen(self, index: int) -> None:
        data = self.camera.itemData(index)
        if not isinstance(data, tuple) or len(data) != 3:
            return
        camera_index, camera_id, camera_name = data
        selected = (int(camera_index), str(camera_id), str(camera_name))
        current = (
            self._settings.camera_index,
            self._settings.camera_id,
            self._settings.camera_name,
        )
        if selected == current:
            return
        self._update(
            camera_index=selected[0],
            camera_id=selected[1],
            camera_name=selected[2],
        )

    def set_camera_status(
        self,
        backend: str,
        *,
        backend_detail: str = "",
        subtype: str = "",
        width: int = 0,
        height: int = 0,
        fps: float = 0.0,
        last_error: str | None = None,
        meeting_active: bool = False,
        unresponsive: bool = False,
        acknowledged: bool = True,
        release_failed: bool = False,
    ) -> None:
        del backend_detail, subtype, width, height, fps
        release_requested = (
            self._pause_reason in ("meeting", "manual_yield")
            or backend == "yielded"
            or (backend == "exclusive" and meeting_active and self._settings.auto_yield_camera)
        )
        transient_release_failed = release_requested and not acknowledged and unresponsive
        disconnected = last_error == "CameraDisconnectedError" and (
            backend == "pending" or unresponsive
        )
        if release_failed:
            text = "無法確認已讓出攝影機；若會議軟體拿不到畫面，請結束 Desk Sentry"
            color = theme.STATUS_COLOR[Status.ERROR]
        elif transient_release_failed:
            text = "無法讓出攝影機，稍後自動重試"
            color = theme.STATUS_COLOR[Status.ERROR]
        elif disconnected:
            text = "選擇的攝影機未連接"
            color = theme.STATUS_COLOR[Status.ERROR]
        elif release_requested and not acknowledged:
            text = "正在讓出攝影機…"
            color = theme.STATUS_COLOR[Status.PAUSED]
        elif release_requested:
            text = "已讓出給視訊會議，結束後自動恢復"
            color = theme.STATUS_COLOR[Status.WATCHING]
        elif backend == "locked":
            text = "已暫停 · 電腦鎖定中"
            color = theme.STATUS_COLOR[Status.PAUSED]
        elif backend == "schedule":
            text = "已暫停 · 非監看時段"
            color = theme.STATUS_COLOR[Status.PAUSED]
        elif not self._settings.armed or backend in ("paused", "manual"):
            text = "已暫停"
            color = theme.STATUS_COLOR[Status.PAUSED]
        elif unresponsive:
            text = "攝影機沒有回應，稍後自動重試"
            color = theme.STATUS_COLOR[Status.ERROR]
        elif backend == "shared":
            text = "共用中，可與視訊會議同時使用"
            color = theme.STATUS_COLOR[Status.CLEAR]
        elif backend == "exclusive":
            text = (
                "相容模式：Teams、Zoom 等會議軟體開麥克風時自動讓出"
                if self._settings.auto_yield_camera
                else "相容模式：開會時需先暫停 Desk Sentry"
            )
            color = theme.STATUS_COLOR[Status.ALERT]
        else:
            text = "連線中…"
            color = theme.STATUS_COLOR[Status.PAUSED]
        presentation = (text, color)
        if presentation == self._camera_status_presentation:
            return
        self._camera_status_presentation = presentation
        self.camera_status.setText(text)
        self.camera_status.setAccessibleName(f"攝影機目前狀態：{text}")
        self.camera_status_dot.setStyleSheet(
            f"background: {color}; border-radius: {theme.D['dot'] // 2}px;"
        )

    def set_camera_diagnostics(self, text: str) -> None:
        self._camera_diagnostics = str(text)
        self.copy_camera_diagnostics.setEnabled(bool(self._camera_diagnostics))

    def _copy_camera_diagnostics(self) -> None:
        QApplication.clipboard().setText(self._camera_diagnostics)
        self.copy_camera_diagnostics.setText("已複製")
        QTimer.singleShot(2000, self._reset_camera_copy_button)

    def _reset_camera_copy_button(self) -> None:
        self.copy_camera_diagnostics.setText("複製診斷資訊")

    def _screen_clicked(self, index: int) -> None:
        entries = self.screen_catalog.entries()
        if not 0 <= index < len(entries):
            return
        settings = self._settings
        selected, _fallback = self.screen_catalog.selected(
            settings.discreet_screen_mode, settings.discreet_screens
        )
        references = list(
            settings.discreet_screens
            if settings.discreet_screen_mode == "selected"
            else (e.reference for e in selected)
        )
        target = entries[index].reference
        matching = [r for r in references if same_screen(r, target)]
        if matching:
            other_connected = [e for e in selected if not same_screen(e.reference, target)]
            if not other_connected:
                self.screen_map.reject(index)
                if settings.discreet_screen_mode != "selected":
                    self._update(
                        discreet_screen_mode="selected", discreet_screens=tuple(references)
                    )
                return
            references = [r for r in references if not same_screen(r, target)]
        else:
            references.append(target)
        self._update(discreet_screen_mode="selected", discreet_screens=tuple(references))

    def _remove_screen(self, reference: dict[str, str]) -> None:
        self._update(
            discreet_screens=tuple(r for r in self._settings.discreet_screens if r != reference)
        )

    def _refresh_screen_ui(self) -> None:
        if not hasattr(self, "screen_map"):
            return
        s = self._settings
        entries = self.screen_catalog.entries()
        selected, _fallback = self.screen_catalog.selected(
            s.discreet_screen_mode, s.discreet_screens
        )
        self.screen_map.configure(
            s.discreet_screen_mode, s.discreet_screens, s.discreet_cue, s.discreet_corner
        )
        self.screen_selection_hint.setText(f"點選切換，已選 {len(selected)}／{len(entries)}")
        while self.offline_screen_layout.count():
            item = self.offline_screen_layout.takeAt(0)
            widget = item.widget() if item else None
            if widget is not None:
                widget.deleteLater()
        missing = [
            r for r in s.discreet_screens if not any(same_screen(r, e.reference) for e in entries)
        ]
        if s.discreet_screen_mode == "selected":
            for ref in missing:
                chip = AppChip(f"螢幕 {ref.get('number', '?')}（未連接）")
                chip.removed.connect(lambda _text, reference=ref: self._remove_screen(reference))
                self.offline_screen_layout.addWidget(chip)
        self.offline_screens.setVisible(s.discreet_screen_mode == "selected" and bool(missing))

    def _refresh_mirror_screen_ui(self) -> None:
        selected = self._settings.mirror_screen
        combo = self.mirror_screen_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("主螢幕", None)
        selected_index = 0
        entries = self.screen_catalog.entries()
        target = resolve_mirror_screen(selected, entries)
        for entry in entries:
            ref = entry.reference
            identity = f"{ref['manufacturer']} {ref['model']}".strip()
            resolution = f"{entry.bounds.width()}×{entry.bounds.height()}"
            label = " · ".join(filter(None, (f"螢幕 {entry.number}", identity, resolution)))
            if entry.primary:
                label += "（主要）"
            combo.addItem(label, entry.reference)
            if entry is target:
                selected_index = combo.count() - 1
        if selected is not None and selected_index == 0:
            combo.addItem("螢幕已中斷連線（暫用主螢幕）", selected)
            selected_index = combo.count() - 1
            combo.setItemData(selected_index, QColor(theme.TEXT_3), Qt.ItemDataRole.ForegroundRole)
        combo.setCurrentIndex(selected_index)
        combo.view().setMinimumWidth(combo.sizeHint().width())
        combo.setToolTip(combo.currentText())
        combo.blockSignals(False)

    def _discreet_changed(self, enabled: bool) -> None:
        self._update(discreet=bool(enabled))

    def _discreet_cue_changed(self, _index: int) -> None:
        self._update(discreet_cue=str(self.discreet_cue.currentData()))

    def _sync_discreet_ui(self) -> None:
        discreet = self._settings.discreet
        self.discreet.blockSignals(True)
        self.discreet.setChecked(discreet)
        self.discreet.blockSignals(False)
        for control, value in (
            (self.discreet_cue, self._settings.discreet_cue),
            (self.discreet_corner, self._settings.discreet_corner),
            (self.discreet_screen_mode, self._settings.discreet_screen_mode),
        ):
            control.blockSignals(True)
            control.setCurrentIndex(max(0, control.findData(value)))
            control.blockSignals(False)

        self._set_dependency(self.discreet_cue_row, discreet)
        dot_selected = self._settings.discreet_cue == "dot"
        self.discreet_corner_row.setVisible(dot_selected)
        self._set_dependency(self.discreet_corner_row, discreet and dot_selected)
        screens_visible = self._settings.discreet_cue != "none"
        self.discreet_screen_row.setVisible(screens_visible)
        self.discreet_screen_detail.setVisible(screens_visible)
        self._set_dependency(self.discreet_screen_row, discreet)
        self._set_dependency(self.discreet_screen_detail, discreet)
        self._refresh_screen_ui()
        for row, notice in self.discreet_disabled_rows:
            self._set_dependency(row, not discreet)
            notice.setVisible(discreet)
        mirror_enabled = not discreet and self.show_mirror.isChecked()
        self._set_dependency(self.mirror_screen_row, mirror_enabled)
        self._set_dependency(self.corner_row, mirror_enabled)
        self.leave_discreet_button.setVisible(discreet)
        self.compact_button.setEnabled(not discreet)
        self.compact_button.setToolTip("低調模式開啟中" if discreet else "小鏡子模式")
        self.mirror.set_discreet(discreet)
        if discreet:
            self._has_frame = False
            self._info_row.hide()

        disguised = self.disguised
        for switch, enabled in (
            (self.disguise, self._settings.disguise),
            (self.scenery, self._settings.scenery),
        ):
            if switch.isChecked() != enabled:
                switch.blockSignals(True)
                switch.setChecked(enabled)
                switch.blockSignals(False)
        self._monitor_block.setVisible(not disguised)
        self.system_panel.setVisible(disguised)
        self.history_button.setVisible(not disguised)
        self.compact_button.setVisible(not disguised)
        self.arm_button.set_disguised(disguised)
        self._overview_title.setText(theme.DISGUISE_NAME if disguised else "總覽")
        self.leave_discreet_button.setText("切換回完整介面" if disguised else "關閉低調模式")
        self.leave_discreet_button.setToolTip(
            "關閉偽裝與低調模式，恢復原本的畫面與提醒"
            if disguised
            else "恢復顯示攝影機畫面與一般提醒"
        )
        self._apply_identity()
        self._sync_responsive_layout(force=True)

    def _run_scenery_preview(self) -> None:
        if self.scenery_sample.scene_demo_running:
            return
        self.scenery_preview_button.setEnabled(False)
        self.scenery_preview_button.setText("預覽中…")

        def finished() -> None:
            self.scenery_preview_button.setEnabled(True)
            self.scenery_preview_button.setText("預覽")

        self.scenery_sample.demo(on_finished=finished)

    def _run_bubble_preview(self) -> None:
        if self.bubble_sample.demo_running:
            return
        self.bubble_preview_button.setEnabled(False)
        self.bubble_preview_button.setText("預覽中…")
        self.bubble_sample.demo()
        if self.on_preview_bubble is not None:
            self.on_preview_bubble()

    def _show_demo_step(self, status: Status | None) -> None:
        """Point at the legend line for the colour now showing; None ends the demo."""

        for legend_status, label in self._legend_labels.items():
            current = (
                status is not None and theme.BUBBLE_LED[legend_status] == (theme.BUBBLE_LED[status])
            )
            label.setStyleSheet(
                f"color: {theme.TEXT}; font-weight: 600;"
                if current
                else f"color: {theme.TEXT_2 if status is not None else theme.TEXT};"
            )
        if status is None:
            self.bubble_preview_button.setEnabled(True)
            self.bubble_preview_button.setText("預覽燈號")

    def _identity_icon(self) -> QIcon:
        if self.disguised:
            return theme.monitor_icon()
        if self._settings.discreet:
            return theme.app_icon()
        return theme.app_icon(theme.STATUS_COLOR[self._last_status])

    def _apply_identity(self) -> None:
        icon = self._identity_icon()
        self._app_icon.setPixmap(icon.pixmap(theme.D["toolbar_icon"], theme.D["toolbar_icon"]))
        self.setWindowIcon(icon)
        self.setWindowTitle(theme.DISGUISE_NAME if self.disguised else "Desk Sentry 後照鏡")
        self._toolbar_title.setText(theme.DISGUISE_NAME if self.disguised else theme.APP_NAME)

    def _sync_mirror_onboarding_visibility(self) -> None:
        wanted = (
            self.isVisible() and not self._settings.discreet and not self._settings.mirror_onboarded
        )
        self._onboarding_holder.setVisible(wanted)
        self.mirror_onboarding_card.setVisible(wanted)

    def _preview_mirror(self) -> None:
        if self.on_preview_mirror is not None:
            self.on_preview_mirror()

    def _complete_mirror_onboarding(self, enabled: bool) -> None:
        self._update(show_mirror=enabled, mirror_onboarded=True)

    def _away_guard_changed(self, enabled: bool) -> None:
        self._update(away_guard=bool(enabled))

    def _sync_away_guard_ui(self) -> None:
        s = self._settings
        for switch, value in (
            (self.away_guard, s.away_guard),
            (self.away_guard_save, s.away_guard_save),
            (self.away_guard_when_locked, s.away_guard_when_locked),
        ):
            if switch.isChecked() != value:
                switch.blockSignals(True)
                switch.setChecked(value)
                switch.blockSignals(False)
        self.away_guard_keep_days.blockSignals(True)
        self.away_guard_keep_days.setCurrentIndex(
            max(0, self.away_guard_keep_days.findData(str(s.away_guard_keep_days)))
        )
        self.away_guard_keep_days.blockSignals(False)
        if self.exclude_self.isChecked() != s.exclude_self:
            self.exclude_self.blockSignals(True)
            self.exclude_self.setChecked(s.exclude_self)
            self.exclude_self.blockSignals(False)
        blind = s.away_guard and not s.exclude_self
        self.away_guard_hint.setText(_AWAY_GUARD_NEEDS_SEAT if blind else _AWAY_GUARD_HINT)
        self.away_guard_hint.setStyleSheet(
            f"color: {theme.STATUS_COLOR[Status.ALERT]};" if blind else ""
        )
        # Progressive disclosure: the guard's options appear only once it is on.
        for row in (self.away_guard_save_row, self.away_guard_locked_row):
            row.setVisible(s.away_guard)
        self.away_guard_keep_row.setVisible(s.away_guard and s.away_guard_save)
        self.away_guard_detail_row.setVisible(s.away_guard or self._unseen_visits > 0)
        self.privacy_label.setText(
            "影像只在記憶體中處理；離座看守照片已加密存在本機。"
            if s.away_guard and s.away_guard_save
            else "影像只在記憶體中處理，不錄影、不存檔。"
        )
        locked_watch = s.away_guard and s.away_guard_when_locked
        self._set_dependency(self.pause_when_locked_row, not locked_watch)
        self.pause_when_locked_notice.setVisible(locked_watch)

    def set_unseen_visits(self, count: int) -> None:
        self._unseen_visits = max(0, int(count))
        text = f"你不在座位時，有 {self._unseen_visits} 次有人靠近，點此查看照片"
        self.visits_banner.setText(text)
        self.visits_banner.setAccessibleName(text)
        self.visits_banner.setVisible(self._unseen_visits > 0)
        self._visits_banner_gap.setVisible(self._unseen_visits > 0)
        self.open_visits_button.setText(
            f"查看離座紀錄（{self._unseen_visits} 則新）" if self._unseen_visits else "查看離座紀錄"
        )
        self.away_guard_detail_row.setVisible(self._settings.away_guard or self._unseen_visits > 0)

    def _sensitivity_changed(self, _index: int) -> None:
        value = str(self.sensitivity.currentData())
        self._sensitivity_hint.setText(_SENSITIVITY_HINT[value])
        self._update(sensitivity=value)

    def _show_mirror_changed(self, enabled: bool) -> None:
        if enabled != self._settings.show_mirror:
            self._update(show_mirror=enabled, mirror_onboarded=True)

    def _diagnostics_changed(self, enabled: bool) -> None:
        self._set_dependency(self.open_diagnostics_row, enabled)
        self._stats.setVisible(enabled)
        self._update(diagnostics=bool(enabled))

    @staticmethod
    def _set_dependency(row: QWidget, enabled: bool) -> None:
        row.setEnabled(enabled)
        effect = row.graphicsEffect()
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(row)
            row.setGraphicsEffect(effect)
        effect.setOpacity(1.0 if enabled else theme.DEPENDENT_DISABLED_OPACITY)

    def _action_changed(self, _index: int) -> None:
        action = str(self.action.currentData())
        self._sync_target_rows()
        if action == "minimize_app":
            self.reload_apps()
        self._update(action=action)

    def _away_action_changed(self, _index: int) -> None:
        action = str(self.away_action.currentData())
        self._set_dependency(self.away_minutes_row, action != "none")
        self._update(away_action=action)
        self._sync_target_rows()

    def _hide_hotkey_style_changed(self, _index: int) -> None:
        style = str(self.hide_hotkey_style.currentData())
        self._update(hide_hotkey_style=style)
        self._set_hide_hotkey_hint()
        self._sync_target_rows()

    def _schedule_enabled_changed(self, enabled: bool) -> None:
        self._set_dependency(self.schedule_fields_row, enabled)
        self._set_dependency(self.schedule_days_row, enabled)
        self._update(schedule_enabled=bool(enabled))

    def _schedule_time_changed(self, _time: QTime) -> None:
        self._update(
            schedule_start=self.schedule_start.time().toString("HH:mm"),
            schedule_end=self.schedule_end.time().toString("HH:mm"),
        )

    def _schedule_days_changed(self) -> None:
        days = tuple(
            day for day, button in enumerate(self.schedule_day_buttons) if button.isChecked()
        )
        self._update(schedule_days=days)

    def reload_apps(self) -> None:
        targets = self._settings.target_apps
        self._render_target_apps()
        self.target_app.blockSignals(True)
        self.target_app.clear()
        self.target_app.addItem("＋ 加入程式…", "")
        seen: set[str] = set()
        apps = self._list_apps()
        for exe, title in sorted(apps, key=lambda item: item[0]):
            exe = exe.strip().lower()
            if not exe or exe in seen or exe in targets:
                continue
            seen.add(exe)
            short = title if len(title) <= 28 else title[:27] + "…"
            self.target_app.addItem(f"{exe}　{short}", exe)
        self.target_app.setCurrentIndex(0)
        full = len(targets) >= MAX_TARGET_APPS
        self.target_app.setEnabled(not full)
        self.target_app.setToolTip("最多 8 個程式" if full else "")
        self.target_app.blockSignals(False)
        self._reload_cover_apps(apps)

    def _reload_cover_apps(self, apps: list[tuple[str, str]]) -> None:
        self.cover_app.blockSignals(True)
        self.cover_app.clear()
        self.cover_app.addItem("不使用", "")
        seen: set[str] = set()
        for exe, title in sorted(apps, key=lambda item: item[0]):
            exe = exe.strip().lower()
            if not exe or exe in seen:
                continue
            seen.add(exe)
            self.cover_app.addItem(exe, exe)
            self.cover_app.setItemData(
                self.cover_app.count() - 1, title, Qt.ItemDataRole.ToolTipRole
            )
        current = self._settings.cover_app
        if current and current not in seen:
            self.cover_app.addItem(current, current)
        self.cover_app.setCurrentIndex(max(0, self.cover_app.findData(current)))
        self._sync_cover_tooltip()
        self.cover_app.blockSignals(False)

    def _sync_cover_tooltip(self, _index: int = 0) -> None:
        self.cover_app.setToolTip(
            str(self.cover_app.currentData(Qt.ItemDataRole.ToolTipRole) or "")
        )

    def _cover_app_chosen(self, _index: int) -> None:
        self._update(cover_app=str(self.cover_app.currentData() or ""))
        self._sync_target_rows()

    def _target_app_chosen(self, _index: int) -> None:
        exe = str(self.target_app.currentData() or "")
        if exe and exe not in self._settings.target_apps:
            self._update(target_apps=(*self._settings.target_apps, exe))
        self.reload_apps()

    def _render_target_apps(self) -> None:
        while self.target_chip_layout.count():
            item = self.target_chip_layout.takeAt(0)
            if item is not None:
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
        self.target_app_chips = []
        for exe in self._settings.target_apps:
            chip = AppChip(exe)
            chip.removed.connect(self._remove_target_app)
            self.target_chip_layout.addWidget(chip)
            self.target_app_chips.append(chip)
        self.target_chips.setVisible(bool(self.target_app_chips))

    def _remove_target_app(self, exe: str) -> None:
        self._update(target_apps=tuple(item for item in self._settings.target_apps if item != exe))
        self.reload_apps()

    def _sync_target_rows(self) -> None:
        minimize_action = str(self.action.currentData()) == "minimize_app"
        away_minimize = (
            hasattr(self, "away_action") and str(self.away_action.currentData()) == "minimize_app"
        )
        hide_minimize = bool(self._settings.hide_hotkey) and (
            not hasattr(self, "hide_hotkey_style")
            or str(self.hide_hotkey_style.currentData()) == "minimize"
        )
        self.target_app_row.setVisible(minimize_action or away_minimize or hide_minimize)
        self.restore_after_alert_row.setVisible(minimize_action or bool(self._settings.cover_app))

    def _set_hide_hotkey_hint(self) -> None:
        style = (
            str(self.hide_hotkey_style.currentData())
            if hasattr(self, "hide_hotkey_style")
            else self._settings.hide_hotkey_style
        )
        self.hide_hotkey_hint.setText(
            "按一下蓋上黑幕，再按一下移開"
            if style == "curtain"
            else "按一下縮小目標程式，再按一下還原"
        )

    def _hotkey_edited(self) -> None:
        text = self.hotkey.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        if conflicts(text, self._settings.hide_hotkey):
            self.hotkey.setKeySequence(QKeySequence(self._settings.mirror_hotkey))
            self.hide_hotkey_hint.setText("與小鏡子快捷鍵相同")
            return
        if any(
            conflicts(text, chord)
            for chord in (self._settings.mark_false_hotkey, self._settings.mark_real_hotkey)
        ):
            self.hotkey.setKeySequence(QKeySequence(self._settings.mirror_hotkey))
            self.hotkey_hint.setText("與標記快捷鍵相同")
            self.hotkey_hint.show()
            return
        ok = bool(text) and (self.on_hotkey is None or self.on_hotkey(text))
        if ok:
            self._update(mirror_hotkey=text)
            self.hotkey_hint.clear()
            self.hotkey_hint.hide()
            self._set_hide_hotkey_hint()
        else:
            self.hotkey.setKeySequence(QKeySequence(self._settings.mirror_hotkey))
            self.hotkey_hint.setText(
                "這個組合被其他程式佔用或不支援，請換一個（需含 Ctrl / Alt / Shift / Win）。"
            )
            self.hotkey_hint.show()

    def _hide_hotkey_edited(self) -> None:
        text = self.hide_hotkey.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        if conflicts(text, self._settings.mirror_hotkey):
            self.hide_hotkey.setKeySequence(QKeySequence(self._settings.hide_hotkey))
            self.hide_hotkey_hint.setText("與小鏡子快捷鍵相同")
            return
        if any(
            conflicts(text, chord)
            for chord in (self._settings.mark_false_hotkey, self._settings.mark_real_hotkey)
        ):
            self.hide_hotkey.setKeySequence(QKeySequence(self._settings.hide_hotkey))
            self.hide_hotkey_hint.setText("與標記快捷鍵相同")
            return
        ok = self.on_hide_hotkey is None or self.on_hide_hotkey(text)
        if ok:
            self._update(hide_hotkey=text)
            self._set_hide_hotkey_hint()
            self._sync_target_rows()
        else:
            self.hide_hotkey.setKeySequence(QKeySequence(self._settings.hide_hotkey))
            self.hide_hotkey_hint.setText(
                "這個組合被其他程式佔用或不支援，請換一個（需含 Ctrl / Alt / Shift / Win）。"
            )

    def _mark_hotkey_edited(self, kind: str) -> None:
        editor, field_name, description = self._mark_hotkey_controls[kind]
        text = editor.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        others = [
            self._settings.mirror_hotkey,
            self._settings.hide_hotkey,
            self._settings.mark_real_hotkey
            if kind == "false_alarm"
            else self._settings.mark_false_hotkey,
        ]
        invalid = bool(text) and parse_hotkey(text) is None
        duplicate = any(conflicts(text, other) for other in others)
        hint = self._mark_hotkey_hints[kind]
        if (
            invalid
            or duplicate
            or (self.on_mark_hotkey is not None and not self.on_mark_hotkey(kind, text))
        ):
            editor.setKeySequence(QKeySequence(getattr(self._settings, field_name)))
            hint.setText("與其他快捷鍵相同" if duplicate else "快捷鍵無法使用，請換一個組合")
            return
        self._update(**{field_name: text})
        hint.setText(description)

    def set_mark_hotkey_unavailable(self, kind: str) -> None:
        self._mark_hotkey_hints[kind].setText("快捷鍵無法使用")

    def _people_changed(self) -> None:
        if self.on_people_changed is not None:
            self.on_people_changed()

    def refresh_people(self) -> None:
        if self.people_editor is not None:
            self.people_editor.refresh()

    def _toggle_autostart(self, enabled: bool) -> None:
        assert self._autostart is not None
        get_autostart, set_autostart = self._autostart
        set_autostart(enabled)
        actual = get_autostart()
        if actual != enabled:
            self.autostart.blockSignals(True)
            self.autostart.setChecked(actual)
            self.autostart.blockSignals(False)

    def _pick_self(self, x: float, y: float) -> None:
        boxes = [Box(*track.box) for track in self._last_tracks]
        zone = zone_for_point(boxes, x, y)
        if zone is not None:
            self._update(self_zone=zone, exclude_self=True)
            self.exclude_self.setChecked(True)

    def update_settings(self, **changes: object) -> None:
        self._update(**changes)

    def _update_check_changed(self, enabled: bool) -> None:
        self._update(update_check_enabled=enabled)

    def _check_updates_clicked(self) -> None:
        if self._shown_update_status() == "available" and not self._update_checking:
            if self.on_open_update:
                self.on_open_update()
        elif self.on_check_updates:
            self.on_check_updates()

    def set_update_checking(self, checking: bool) -> None:
        self._update_checking = checking
        self.refresh_update_status()

    def _shown_update_status(self) -> str:
        status = self._settings.update_last_status
        # Sharing an installation/config with a release must not make a dev
        # build offer a saved automatic result. Manual dev results have their
        # own persisted status; keep the original release record intact.
        if "+" in self._display_version and status in (
            "available",
            "latest",
            "ignored",
            "cooling",
            "incomplete",
        ):
            return "never"
        return status

    def refresh_update_status(self, *, now: datetime | None = None) -> None:
        settings = self._settings
        status, version = self._shown_update_status(), settings.update_latest_version
        text = "尚未檢查"
        stamp = ""
        if settings.update_last_checked > 0:
            try:
                checked = datetime.fromtimestamp(settings.update_last_checked)
                today = (now or datetime.now()).date()
                stamp = checked.strftime(
                    "今天 %H:%M 檢查" if checked.date() == today else "%m/%d %H:%M 檢查"
                )
            except (ValueError, OverflowError, OSError):
                pass
        if self._update_checking:
            text = "檢查中…"
        elif status == "latest":
            text = "已是最新版" + (f" · {stamp}" if stamp else "")
        elif status == "available":
            text = f"有新版 {version}"
        elif status == "ignored":
            text = f"已略過 {version}" + (f" · {stamp}" if stamp else "")
        elif status == "cooling":
            # Say why nothing is offered yet, or a manual check looks broken.
            text = f"新版 {version} 剛發佈，滿 3 天確認穩定後再提醒"
        elif status == "incomplete":
            text = f"新版 {version} 的檔案不完整，暫不提供"
        elif status == "error":
            text = "無法連線 GitHub，稍後再試"
        elif status == "development":
            text = (
                # Full dev version is already in the footer; keep this to one line.
                f"開發版 · 最新正式版 {version}" if version else "開發版"
            )
        self.update_status_label.setText(text)
        available = status == "available" and not self._update_checking
        self.update_status_label.setStyleSheet(f"color: {theme.ACCENT};" if available else "")
        self.skip_update_button.setVisible(available)
        self.check_updates_button.setText("前往下載" if available else "立即檢查")
        self.check_updates_button.setEnabled(not self._update_checking)
        self.check_updates_button.setStyleSheet(
            f"color: {theme.TEXT_3};" if self._update_checking else ""
        )

    def set_self_zone(self, zone: tuple[float, float, float, float]) -> None:
        self._settings = replace(self._settings, self_zone=zone)

    def set_unseen(self, count: int) -> None:
        self.history_button.set_badge(count)

    def set_pause_reason(
        self,
        reason: str | None,
        *,
        now: datetime | None = None,
        next_start: datetime | None = None,
        acknowledged: bool = True,
    ) -> None:
        self._pause_reason = reason
        pause_copy = {
            "locked": "已暫停 · 電腦鎖定中",
            "schedule": "已暫停 · 非監看時段",
        }
        copy = pause_copy.get(reason) if reason is not None else None
        if reason in ("meeting", "manual_yield"):
            if not acknowledged:
                copy = "正在讓出攝影機"
            elif reason == "meeting":
                copy = "已暫停 · 會議中（已讓出攝影機）"
            else:
                copy = "已暫停 · 已讓出攝影機"
        self.pause_reason.setText(copy or "")
        self.pause_reason.setVisible(copy is not None)

        automatic_detail: str | None = None
        if reason == "locked":
            automatic_detail = "電腦鎖定中"
        elif reason == "schedule":
            current = now or datetime.now()
            boundary = next_start or next_boundary(
                current,
                self._settings.schedule_start,
                self._settings.schedule_end,
                self._settings.schedule_days,
            )
            automatic_detail = "非監看時段"
            if boundary is not None:
                start_copy = boundary.strftime("%H:%M")
                if boundary.date() != current.date():
                    start_copy = f"週{_WEEKDAYS[boundary.weekday()]} {start_copy}"
                automatic_detail = f"非監看時段 · {start_copy} 自動開始"
        elif reason in ("meeting", "manual_yield"):
            automatic_detail = copy
        self.mirror.set_automatic_pause_detail(automatic_detail)
        self._render_armed()

    def _retry_camera(self) -> None:
        if self.on_retry_camera is not None:
            self.on_retry_camera()
        # Also refresh the picker: the camera may have come back under a new entry.
        self._request_camera_list(show_loading=False)

    def _resume_if_manual(self) -> None:
        if self._pause_reason not in _AUTOMATIC_PAUSE_REASONS:
            self.toggle_armed()

    def toggle_armed(self) -> None:
        self._update(armed=not self._settings.armed)
        self._render_armed()

    def set_armed(self, armed: bool) -> None:
        if armed != self._settings.armed:
            self.toggle_armed()

    def _render_armed(self) -> None:
        self.arm_button.set_armed(self._settings.armed)
        self.arm_button.set_automatic_pause(
            self._settings.armed and self._pause_reason in _AUTOMATIC_PAUSE_REASONS
        )

    def show_snapshot(self, snap: Snapshot) -> None:
        if self.tour_running:
            # Kept for the moment the tour ends; meanwhile the illustration stays.
            self._snapshot_during_tour = snap
            return
        if self._settings.discreet:
            snap = replace(
                snap,
                frame=None,
                tracks=(),
                self_zone=None,
                alert_thumbnail=None,
                alert_face=None,
            )
            self._last_tracks = ()
        if snap.frame is not None:
            self._last_tracks = snap.tracks
        self._render_status(snap)
        if self.isVisible() and not self.isMinimized():
            self.mirror.set_snapshot(snap)

    def _render_status(self, snap: Snapshot) -> None:
        self._last_status = snap.status
        if self._settings.discreet or snap.status in (
            Status.PAUSED,
            Status.NO_CAMERA,
            Status.ERROR,
        ):
            self._has_frame = False
        elif snap.frame is not None:
            self._has_frame = True
        self._info_row.setVisible(self._has_frame)
        title, detail = theme.STATUS_TEXT[snap.status]
        if snap.status in (Status.ALERT, Status.APPROACHING) and snap.intruders > 1:
            detail = f"{snap.intruders} 人在你身後移動"
        self._status_title.setText(title)
        self._status_detail.setText(detail)
        icon = self._identity_icon()
        self._app_icon.setPixmap(icon.pixmap(theme.D["toolbar_icon"], theme.D["toolbar_icon"]))
        self.setWindowIcon(icon)
        self.arm_button.set_status(snap.status)
        self._people_stats.setText(
            f"畫面中其他人 {snap.people}" if snap.people else "畫面中沒有其他人"
        )
        # "Away" while the user is looking at this window means the saved seat
        # no longer matches them: say how to fix it instead of only waiting.
        seat_hint = _SEAT_HINT_AWAY if snap.status is Status.AWAY else _SEAT_HINT
        if self._info_hint.full_text != seat_hint:
            self._info_hint.setText(seat_hint)
        if snap.status in (Status.PAUSED, Status.NO_CAMERA, Status.ERROR):
            self._stats.setText("—")
        else:
            self._stats.setText(f"{snap.camera_fps:0.1f} fps · {snap.latency_ms:0.0f} ms")

    def _restore_geometry(self, saved: tuple[int, int, int, int] | None) -> None:
        """Reopen where the user left the window, if that screen still exists."""

        if saved is None:
            return
        rect = QRect(*saved)
        # Enough of the title bar must be reachable to drag the window back.
        grip = QRect(rect.x() + 40, rect.y(), max(1, rect.width() - 80), 30)
        if any(s.availableGeometry().intersects(grip) for s in QGuiApplication.screens()):
            self.setGeometry(rect)

    def nativeEvent(  # noqa: N802 - Qt API
        self, event_type: QByteArray | bytes | bytearray | memoryview, message: int, /
    ) -> object:
        # Only a move or resize the user finished (not one made by code) is
        # remembered, and only then do the floating widgets follow the window.
        if message and event_type == b"windows_generic_MSG":
            packet = wintypes.MSG.from_address(int(message))
            if packet.message == _WM_EXITSIZEMOVE:
                QTimer.singleShot(0, self, self._user_moved)
        return False, 0

    def _user_moved(self) -> None:
        if self.isVisible() and not (self.isMinimized() or self.isMaximized()):
            g = self.geometry()
            geometry = (g.x(), g.y(), g.width(), g.height())
            if geometry != self._settings.window_geometry:
                self._update(window_geometry=geometry)
        if self.on_user_moved is not None:
            self.on_user_moved()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        if self.allow_close:
            event.accept()
            return
        event.ignore()
        self.hide()
        if self.on_hide_to_tray is not None:
            self.on_hide_to_tray()
