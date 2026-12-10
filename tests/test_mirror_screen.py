"""Monitor preferences and placement through real mirror alerts and previews."""

import pytest
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication

from desk_sentry import config
from desk_sentry.app import _diagnostics_settings
from desk_sentry.config import Settings
from desk_sentry.engine import Snapshot
from desk_sentry.sentry import Status
from desk_sentry.ui import discreet, motion, theme
from desk_sentry.ui.discreet import ScreenCatalog, same_screen, screen_reference
from desk_sentry.ui.main_window import MainWindow, resolve_mirror_screen
from desk_sentry.ui.overlays import MirrorPopup
from test_app_review05c import local_app as local_app
from test_cue_screens10 import Screen


def test_unplugging_selected_twin_falls_back_to_primary(local_app, mirror_monitors):
    build, path, _ = local_app
    primary, twin, connected, catalog = mirror_monitors
    selected = Screen(3, QRect(1920, 80, 1600, 900), serial=twin.serial)
    connected.append(selected)
    config.save(Settings(show_mirror=True), path)
    app = build()
    picker = app.window.mirror_screen_combo
    picker.setCurrentIndex(3)
    saved = screen_reference(selected, 3)
    app._on_snapshot(Snapshot(Status.ALERT, alert_started=True))
    assert app.popup.geometry().topRight() == selected.available.topRight()

    connected.remove(selected)
    catalog.refresh()
    assert picker.currentText() == "螢幕已中斷連線（暫用主螢幕）"
    assert app.popup.isVisible()
    assert app.popup.geometry().topRight() == primary.available.topRight()
    assert app.window.settings.mirror_screen == config.load(path).mirror_screen == saved

    selected.display = "DISPLAY4"  # The original geometry still distinguishes the reconnected twin.
    connected.append(selected)
    catalog.refresh()
    assert picker.currentIndex() == 3
    assert app.popup.geometry().topRight() == selected.available.topRight()


def test_unidentified_monitor_tracks_stable_name_until_unplugged(local_app, mirror_monitors):
    build, path, _ = local_app
    primary, selected, connected, catalog = mirror_monitors
    primary.serial = selected.serial = ""  # Both also report empty model and manufacturer.
    saved = screen_reference(selected, 2)
    config.save(Settings(show_mirror=True, mirror_screen=saved), path)
    app = build()
    picker = app.window.mirror_screen_combo
    app.window.mirror_preview_button.click()

    selected.rect = QRect(1920, 0, 1080, 1920)
    selected.available = selected.rect.adjusted(0, 0, 0, -40)
    catalog.refresh()
    assert picker.currentIndex() == 2
    assert app.popup.geometry().topRight() == selected.available.topRight()

    connected.remove(selected)
    catalog.refresh()
    assert picker.currentText() == "螢幕已中斷連線（暫用主螢幕）"
    assert app.popup.geometry().topRight() == primary.available.topRight()
    assert app.window.settings.mirror_screen == config.load(path).mirror_screen == saved


def test_geometry_alone_does_not_identify_a_monitor(mirror_monitors):
    _, selected, _, catalog = mirror_monitors
    selected.serial = selected.display = ""
    saved = screen_reference(selected, 2)
    assert resolve_mirror_screen(saved, catalog.entries()) is None


@pytest.mark.parametrize("preview", [False, True], ids=["alert", "preview"])
def test_changing_target_moves_visible_mirror(local_app, mirror_monitors, preview):
    build, path, _ = local_app
    primary, side, _, _ = mirror_monitors
    side.rect = QRect(-540, 120, 540, 900)
    side.available = side.rect.adjusted(0, 0, 0, -40)
    config.save(
        Settings(show_mirror=True, mirror_width=720, mirror_screen=screen_reference(primary, 1)),
        path,
    )
    app = build()
    if preview:
        app.window.mirror_preview_button.click()
    else:
        app._on_snapshot(Snapshot(Status.ALERT, alert_started=True))
    assert app.popup.geometry().topRight() == primary.available.topRight()
    original_width = app.popup.width()

    app.window.mirror_screen_combo.setCurrentIndex(2)
    assert app.popup.isVisible() and app.popup.previewing is preview
    assert app.popup.geometry().topRight() == side.available.topRight()
    assert side.available.contains(app.popup.geometry())
    app.window.mirror_screen_combo.setCurrentIndex(1)
    assert app.popup.width() == original_width > side.available.width()


@pytest.mark.parametrize("shared_name", [False, True], ids=["by-name", "by-geometry"])
def test_matching_serial_keeps_second_monitor_selected(local_app, mirror_monitors, shared_name):
    build, path, _ = local_app
    primary, side, _, catalog = mirror_monitors
    side.serial = primary.serial
    if shared_name:
        side.display = primary.display
    config.save(Settings(show_mirror=True), path)
    app = build()
    picker = app.window.mirror_screen_combo
    picker.setCurrentIndex(2)
    saved = screen_reference(side, 2)
    if not shared_name:
        # Name takes priority even when the two monitors exchange positions.
        primary.rect, side.rect = side.rect, primary.rect
        primary.available, side.available = side.available, primary.available
    catalog.refresh()
    app.window.mirror_preview_button.click()
    assert picker.currentIndex() == 2
    assert app.popup.geometry().topRight() == side.available.topRight()
    assert config.load(path).mirror_screen == saved


def test_renamed_serialless_monitor_is_never_guessed_by_elimination(
    local_app, mirror_monitors, monkeypatch
):
    """A lone same-model survivor may be the unplugged twin: fall back to the primary."""
    build, path, _ = local_app
    primary, side, _, catalog = mirror_monitors
    monkeypatch.setattr(side, "serialNumber", lambda: "")
    monkeypatch.setattr(primary, "model", lambda: "Other model")
    saved = screen_reference(side, 2)
    config.save(Settings(show_mirror=True, mirror_screen=saved), path)
    app = build()
    side.display = "DISPLAY4"
    side.rect = QRect(1920, 0, 1080, 1920)
    side.available = side.rect.adjusted(0, 0, 0, -40)
    catalog.refresh()
    app.window.mirror_preview_button.click()
    assert app.window.mirror_screen_combo.count() == 4
    assert app.window.mirror_screen_combo.currentIndex() == 3
    assert app.popup.geometry().topRight() == primary.available.topRight()
    assert app.window.settings.mirror_screen == config.load(path).mirror_screen == saved


@pytest.mark.parametrize("rename", [False], ids=["stable-name"])
def test_serialless_monitor_survives_layout_change(local_app, mirror_monitors, monkeypatch, rename):
    build, path, _ = local_app
    primary, side, _, catalog = mirror_monitors
    monkeypatch.setattr(side, "serialNumber", lambda: "")
    if rename:
        monkeypatch.setattr(primary, "model", lambda: "Other model")
    saved = screen_reference(side, 2)
    config.save(Settings(show_mirror=True, mirror_screen=saved), path)
    app = build()
    app.window.mirror_preview_button.click()
    if rename:
        side.display = "DISPLAY4"
    side.rect = QRect(1920, 0, 1080, 1920)
    side.available = side.rect.adjusted(0, 0, 0, -40)
    catalog.refresh()
    assert app.window.mirror_screen_combo.currentIndex() == 2
    assert app.window.mirror_screen_combo.count() == 3
    assert app.popup.geometry().topRight() == side.available.topRight()
    assert app.window.settings.mirror_screen == config.load(path).mirror_screen == saved


def test_mirror_caption_describes_selected_monitor(qtbot):
    window = MainWindow(Settings(), lambda _: None, list_cameras=list)
    qtbot.addWidget(window)
    assert window.show_mirror_caption.text() == (
        "有人從身後靠近時，在所選螢幕的角落顯示鏡頭畫面；旁人也看得到。"
    )


@pytest.mark.parametrize(
    ("corner", "anchor"),
    [
        ("top-left", QRect.topLeft),
        ("top-right", QRect.topRight),
        ("bottom-left", QRect.bottomLeft),
        ("bottom-right", QRect.bottomRight),
    ],
)
def test_wide_popup_fits_narrow_screen_throughout_entry(qtbot, monkeypatch, corner, anchor):
    monkeypatch.setattr(motion, "animations_enabled", lambda: True)
    side = Screen(2, QRect(-540, 80, 540, 800))
    side.available = side.rect.adjusted(12, 20, -12, -40)
    popup = MirrorPopup(screen_provider=lambda: side)
    qtbot.addWidget(popup)
    popup.corner = corner
    popup.mirror_width = 720
    popup.preview()
    assert side.available.contains(popup.geometry())
    qtbot.waitUntil(lambda: anchor(popup.geometry()) == anchor(side.available))
    assert popup.width() == side.available.width()
    inset = theme.D["popup_shadow"] + theme.D["popup_card_padding"]
    content_height = (
        popup.height() - 2 * inset - theme.D["popup_title_height"] - theme.D["popup_content_gap"]
    )
    assert content_height == round((popup.width() - 2 * inset) * 9 / 16)


def test_hover_controls_stay_inside_short_screen(qtbot, monkeypatch):
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    side = Screen(2, QRect(-320, 0, 320, 240))
    popup = MirrorPopup(screen_provider=lambda: side)
    qtbot.addWidget(popup)
    popup.corner = "bottom-left"
    popup.mirror_width = 720
    popup.update_snapshot(Snapshot(Status.ALERT, alert_started=True))
    point = QPointF(3, 3)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()
    assert side.available.contains(popup.geometry())
    assert popup.geometry().bottomLeft() == side.available.bottomLeft()


def test_mirror_screen_defaults_and_settings_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    assert Settings().mirror_screen is None
    path.write_text('{"mirror_corner":"bottom-left"}', encoding="utf-8")
    legacy = config.load(path)
    assert legacy.mirror_screen is None
    assert legacy.mirror_corner == "bottom-left"

    reference = screen_reference(Screen(2, QRect(-1600, 120, 1600, 900)), 2)
    for invalid in ("2", [], {}, {"number": "2"}, {**reference, "geometry": None}):
        assert Settings(mirror_screen=invalid).normalized().mirror_screen is None
    config.save(Settings(mirror_screen=reference).normalized(), path)
    assert config.load(path).mirror_screen == reference


def test_mirror_screen_reference_stays_out_of_diagnostics():
    assert "mirror_screen" not in _diagnostics_settings(
        Settings(mirror_screen=screen_reference(Screen()))
    )


@pytest.fixture
def mirror_monitors(monkeypatch):
    primary = Screen(1, QRect(0, 0, 1920, 1080))
    side = Screen(2, QRect(-1600, 120, 1600, 900))
    side.available = side.rect.adjusted(40, 24, -12, -50)
    connected = [primary, side]
    catalog = ScreenCatalog(lambda: connected.copy(), lambda: primary)
    monkeypatch.setattr(discreet, "ScreenCatalog", lambda *_: catalog)
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    return primary, side, connected, catalog


@pytest.mark.parametrize(
    ("corner", "anchor"),
    [
        ("top-left", QRect.topLeft),
        ("top-right", QRect.topRight),
        ("bottom-left", QRect.bottomLeft),
        ("bottom-right", QRect.bottomRight),
    ],
)
def test_alert_on_selected_monitor(local_app, mirror_monitors, corner, anchor):
    build, path, _ = local_app
    _, side, _, _ = mirror_monitors
    config.save(
        Settings(show_mirror=True, mirror_screen=screen_reference(side, 2), mirror_corner=corner),
        path,
    )
    instance = build()
    instance._on_snapshot(Snapshot(Status.ALERT, alert_started=True))
    popup = instance.popup
    assert popup.isVisible()
    assert side.available.contains(popup.geometry())
    assert anchor(popup.geometry()) == anchor(side.available)


@pytest.mark.parametrize("onboarded", [True, False])
def test_mirror_previews_follow_disconnect_and_reconnect(local_app, mirror_monitors, onboarded):
    build, path, _ = local_app
    primary, side, connected, catalog = mirror_monitors
    saved = screen_reference(side, 2)
    config.save(
        Settings(show_mirror=onboarded, mirror_onboarded=onboarded, mirror_screen=saved), path
    )
    instance = build(start_hidden=False)
    window = instance.window
    preview = window.mirror_preview_button if onboarded else window.mirror_onboarding_preview_button
    preview.click()
    assert instance.popup.previewing
    assert instance.popup.geometry().topRight() == side.available.topRight()
    messages = list(instance.tray.messages)
    connected.remove(side)
    catalog.refresh()
    assert instance.popup.isVisible() and instance.popup.previewing
    assert instance.popup.geometry().topRight() == primary.available.topRight()
    preview.click()
    assert instance.popup.geometry().topRight() == primary.available.topRight()
    assert window.settings.mirror_screen == config.load(path).mirror_screen == saved
    connected.append(side)
    catalog.refresh()
    assert instance.popup.geometry().topRight() == side.available.topRight()
    assert instance.tray.messages == messages


def test_mirror_screen_picker_tracks_catalog_selection_and_disconnect(qtbot):
    screens = [Screen(1, QRect(0, 0, 1920, 1080)), Screen(2, QRect(1920, 0, 2560, 1440))]
    catalog = ScreenCatalog(lambda: screens, lambda: screens[0])
    saved = []
    window = MainWindow(
        Settings(show_mirror=True, mirror_screen=screen_reference(screens[1], 2)),
        saved.append,
        screen_catalog=catalog,
        list_cameras=list,
    )
    qtbot.addWidget(window)

    assert window.mirror_screen_combo.itemText(0) == "主螢幕"
    assert window.mirror_screen_combo.itemData(0) is None
    assert window.mirror_screen_combo.count() == 3
    assert window.mirror_screen_combo.itemText(1) == ("螢幕 1 · DELL U2720Q · 1920×1080（主要）")
    assert window.mirror_screen_combo.itemText(2) == "螢幕 2 · DELL U2720Q · 2560×1440"
    assert window.mirror_screen_combo.currentIndex() == 2

    window.mirror_screen_combo.setCurrentIndex(0)
    assert window.settings.mirror_screen is None
    assert saved[-1].mirror_screen is None

    window.mirror_screen_combo.setCurrentIndex(1)
    assert window.settings.mirror_screen == screen_reference(screens[0], 1)
    assert saved[-1].mirror_screen == screen_reference(screens[0], 1)

    window.mirror_screen_combo.setCurrentIndex(2)
    selected = dict(window.settings.mirror_screen)
    screens[1].rect = QRect(1920, 0, 2048, 1152)
    catalog.refresh()
    assert window.mirror_screen_combo.currentText() == "螢幕 2 · DELL U2720Q · 2048×1152"
    assert same_screen(window.mirror_screen_combo.currentData(), selected)
    assert window.settings.mirror_screen == selected

    screens.pop()
    catalog.refresh()
    assert window.mirror_screen_combo.currentIndex() == window.mirror_screen_combo.count() - 1
    assert window.mirror_screen_combo.currentText() == "螢幕已中斷連線（暫用主螢幕）"
    assert (
        window.mirror_screen_combo.itemData(
            window.mirror_screen_combo.currentIndex(), Qt.ItemDataRole.ForegroundRole
        )
        is not None
    )
    assert window.settings.mirror_screen == selected


def test_mirror_screen_row_follows_show_mirror_and_tab_order(qtbot):
    screen = Screen(1, QRect(0, 0, 1920, 1080))
    window = MainWindow(
        Settings(show_mirror=False, mirror_onboarded=True),
        lambda _settings: None,
        screen_catalog=ScreenCatalog(lambda: [screen], lambda: screen),
        list_cameras=list,
    )
    qtbot.addWidget(window)

    assert not window.mirror_screen_row.isEnabled()
    window.show_mirror.click()
    assert window.mirror_screen_row.isEnabled()
    assert window.corner_row.isEnabled()
    window.show()
    window.show_page("alerts")
    window.mirror_screen_combo.setFocus()
    qtbot.keyClick(window.mirror_screen_combo, Qt.Key.Key_Tab)
    assert window.focusWidget() is window.corner_combo
    qtbot.keyClick(window.corner_combo, Qt.Key.Key_Tab)
    assert window.focusWidget() is window.mirror_preview_button


def test_hover_leave_restores_compact_mirror_size_and_aspect(qtbot, monkeypatch):
    from PySide6.QtCore import QEvent

    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    screen = Screen(2, QRect(1920, 0, 1920, 1080))
    popup = MirrorPopup(screen_provider=lambda: screen)
    qtbot.addWidget(popup)
    popup.corner = "bottom-right"
    popup.mirror_width = 240
    popup.update_snapshot(Snapshot(Status.APPROACHING, alert_started=True))
    QApplication.processEvents()
    before = popup._view.size()

    point = QPointF(3, 3)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()
    assert popup.width() > 240 + 2 * theme.D["popup_shadow"]
    assert abs(popup._view.width() * 9 - popup._view.height() * 16) <= 16

    QApplication.sendEvent(popup, QEvent(QEvent.Type.Leave))
    QApplication.processEvents()

    assert popup._view.size() == before
    assert abs(popup._view.width() * 9 - popup._view.height() * 16) <= 16
    assert popup.geometry().bottomRight() == screen.available.bottomRight()


def test_hovered_mirror_refits_when_target_screen_changes(qtbot, monkeypatch):
    from PySide6.QtCore import QEvent

    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    wide = Screen(1, QRect(0, 0, 1920, 1080))
    narrow = Screen(2, QRect(1920, 80, 320, 500))
    current = [wide]
    popup = MirrorPopup(screen_provider=lambda: current[0])
    qtbot.addWidget(popup)
    popup.corner = "bottom-right"
    popup.mirror_width = 240
    popup.update_snapshot(Snapshot(Status.APPROACHING, alert_started=True))
    point = QPointF(3, 3)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()

    current[0] = narrow
    popup.realign_if_visible()
    QApplication.processEvents()

    assert narrow.available.contains(popup.geometry())
    assert abs(popup._view.width() * 9 - popup._view.height() * 16) <= 16
    QApplication.sendEvent(popup, QEvent(QEvent.Type.Leave))
    QApplication.processEvents()
    assert narrow.available.contains(popup.geometry())
    assert popup.geometry().bottomRight() == narrow.available.bottomRight()


def test_hover_actions_remain_inside_tiny_screen(qtbot, monkeypatch):
    from PySide6.QtCore import QEvent

    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    tiny = Screen(2, QRect(1920, 80, 120, 120))
    popup = MirrorPopup(screen_provider=lambda: tiny)
    qtbot.addWidget(popup)
    popup.corner = "bottom-right"
    popup.mirror_width = 240
    popup.update_snapshot(Snapshot(Status.APPROACHING, alert_started=True))
    point = QPointF(3, 3)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()
    assert tiny.available.contains(popup.geometry())

    QApplication.sendEvent(popup, QEvent(QEvent.Type.Leave))
    QApplication.processEvents()
    assert tiny.available.contains(popup.geometry())
    assert popup.geometry().bottomRight() == tiny.available.bottomRight()


def test_alert_escalation_refits_header_while_hovered(qtbot, monkeypatch):
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    screen = Screen(1, QRect(0, 0, 1920, 1080))
    popup = MirrorPopup(screen_provider=lambda: screen)
    qtbot.addWidget(popup)
    popup.corner = "bottom-right"
    popup.mirror_width = 240
    popup.update_snapshot(Snapshot(Status.ALERT, alert_started=True))
    point = QPointF(3, 3)
    QApplication.sendEvent(popup, QEnterEvent(point, point, point))
    QApplication.processEvents()

    popup.update_snapshot(Snapshot(Status.APPROACHING))
    QApplication.processEvents()

    header = popup._header_layout
    assert header.geometry().width() >= header.minimumSize().width()
    assert popup.geometry().bottomRight() == screen.available.bottomRight()
