"""桌面佈景: the people behind the user as small figures, never a picture."""

from dataclasses import fields
from unittest.mock import Mock

import numpy as np
import pytest
from pytestqt.qtbot import QtBot

from desk_sentry import config
from desk_sentry.config import Settings
from desk_sentry.engine import Snapshot, TrackView
from desk_sentry.sentry import Role, Status
from desk_sentry.ui import motion, theme
from desk_sentry.ui import scenery as scenery_module
from desk_sentry.ui.main_window import MainWindow
from desk_sentry.ui.scenery import FIGURE_COLOR, SceneryStrip, demo_tracks
from test_app_hide04 import app_with
from test_app_review05c import local_app as local_app

pytestmark = pytest.mark.usefixtures("qapp")

SELF = TrackView(1, (0.30, 0.25, 0.64, 1.0), Role.SELF, 0.9)


def _strip(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> SceneryStrip:
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    strip = SceneryStrip()
    qtbot.addWidget(strip)
    return strip


def test_each_tracked_person_becomes_one_figure_and_the_user_is_not_drawn(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    strip = _strip(qtbot, monkeypatch)
    strip.set_scene(
        (
            SELF,
            TrackView(2, (0.70, 0.40, 0.80, 0.60), Role.PASSING, 0.7),
            TrackView(3, (0.10, 0.10, 0.30, 0.90), Role.APPROACHING, 0.9),
        ),
        Status.APPROACHING,
    )
    figures = strip.figures
    assert set(figures) == {2, 3}
    # Mirrored like the preview: camera-right is the user's left, so screen-left.
    assert figures[2][0] == pytest.approx(0.25) and figures[3][0] == pytest.approx(0.80)
    # Size is how much of the frame the person fills: nearer is bigger.
    assert figures[2][1] == pytest.approx(0.20) and figures[3][1] == pytest.approx(0.80)
    assert figures[2][2] is Role.PASSING and figures[3][2] is Role.APPROACHING
    strip.grab()  # paints without error

    strip.set_scene((SELF,), Status.CLEAR)
    assert strip.figures == {}


def test_every_role_has_a_colour_and_alerting_ones_use_the_status_colours() -> None:
    assert set(FIGURE_COLOR) == set(Role) - {Role.SELF}
    assert FIGURE_COLOR[Role.INTRUDER] == theme.STATUS_COLOR[Status.ALERT]
    assert FIGURE_COLOR[Role.APPROACHING] == theme.STATUS_COLOR[Status.APPROACHING]
    assert FIGURE_COLOR[Role.FAR] == FIGURE_COLOR[Role.PENDING]


def test_figures_glide_to_new_positions_and_fade_out(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Forced on: a machine with animations switched off (CI runners) snaps instead.
    monkeypatch.setattr(motion, "animations_enabled", lambda: True)
    strip = SceneryStrip()
    qtbot.addWidget(strip)
    strip.show()
    strip.set_scene((TrackView(2, (0.70, 0.40, 0.80, 0.60), Role.PASSING, 0.7),), Status.WATCHING)
    strip.set_scene((TrackView(2, (0.10, 0.40, 0.20, 0.60), Role.PASSING, 0.7),), Status.WATCHING)
    figure = strip._figures[2]
    assert figure.x == pytest.approx(0.25) and figure.target_x == pytest.approx(0.85)
    qtbot.waitUntil(lambda: abs(figure.x - 0.85) < 0.02, timeout=3000)
    strip.set_scene((), Status.CLEAR)
    assert strip.figures == {}  # gone from the data at once
    qtbot.waitUntil(lambda: not strip._figures, timeout=3000)  # and from the picture soon
    qtbot.waitUntil(lambda: not strip._frame_timer.isActive(), timeout=1000)  # idle: no timer


def test_scenery_shows_no_camera_image_no_text_and_a_neutral_menu(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    strip = _strip(qtbot, monkeypatch)
    assert strip.windowTitle() == theme.SCENERY_NAME
    texts = [strip.windowTitle(), strip.toolTip()]
    texts += [action.text() for action in strip.build_menu().actions()]
    for text in texts:
        for word in ("後照鏡", "監看", "偵測", "攝影機", "Desk Sentry", "有人", "提醒"):
            assert word not in text, text
    # The only inputs are boxes and roles: there is nowhere to hand it a frame.
    assert "frame" not in {field.name for field in fields(TrackView)}
    strip.toggle_expanded()
    assert strip.height() == scenery_module.HEIGHT  # the bubble's details do not apply


def test_demo_plays_one_scripted_visitor_then_clears(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    roles = [track.role for t in range(0, 60) for track in demo_tracks(t / 10)]
    order = [r for index, r in enumerate(roles) if index == 0 or r is not roles[index - 1]]
    assert order == [Role.PASSING, Role.INTRUDER, Role.APPROACHING, Role.INTRUDER]
    assert demo_tracks(0.0) == () and demo_tracks(5.9) == ()

    monkeypatch.setattr(scenery_module, "DEMO_SECONDS", 0.3)
    strip = SceneryStrip()
    qtbot.addWidget(strip)
    strip.show()
    finished: list[bool] = []
    strip.demo(on_finished=lambda: finished.append(True))
    assert strip.scene_demo_running
    strip.set_scene((TrackView(9, (0.4, 0.4, 0.5, 0.6), Role.PASSING, 0.7),), Status.WATCHING)
    assert 9 not in strip.figures  # the live scene waits for the demo to end
    qtbot.waitUntil(lambda: finished == [True], timeout=3000)
    assert not strip.scene_demo_running


def test_scenery_setting_brings_discreet_mode_and_is_dropped_with_it(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    window = MainWindow(Settings(mirror_onboarded=True), seen.append)
    qtbot.addWidget(window)
    window.show()
    window.show_page("privacy")
    assert window.page_of(window.scenery) == "privacy"
    window.scenery.click()
    assert seen[-1].scenery is True and seen[-1].discreet is True
    assert seen[-1].disguise is False  # independent of the system-monitor disguise
    window.discreet.click()
    assert seen[-1].scenery is False and seen[-1].discreet is False
    assert not window.scenery.isChecked()
    assert Settings(scenery=True, discreet=False).normalized().scenery is False


def test_scenery_card_has_a_preview_that_cannot_be_restarted(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scenery_module, "DEMO_SECONDS", 0.3)
    window = MainWindow(Settings(mirror_onboarded=True), lambda _settings: None)
    qtbot.addWidget(window)
    window.show()
    window.reveal(window.scenery_sample_row)
    assert window.scenery_sample.isVisible() and window.scenery_sample.embedded
    window.scenery_preview_button.click()
    assert not window.scenery_preview_button.isEnabled()
    assert window.scenery_preview_button.text() == "預覽中…"
    qtbot.waitUntil(window.scenery_preview_button.isEnabled, timeout=3000)
    assert window.scenery_preview_button.text() == "預覽"


def test_scenery_settings_round_trip(tmp_path) -> None:
    path = tmp_path / "settings.json"
    config.save(Settings(discreet=True, scenery=True, scenery_position=(12, 34)), path)
    loaded = config.load(path)
    assert loaded.scenery is True and loaded.scenery_position == (12, 34)
    assert Settings().scenery is False


def test_app_feeds_the_scenery_positions_only_and_it_replaces_the_corner_dot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("desk_sentry.app.time.monotonic", lambda: 0.0)
    settings = Settings(
        discreet=True, scenery=True, discreet_cue="dot", show_mirror=True, mirror_onboarded=True
    )
    instance = app_with(settings)
    instance.discreet_cue = Mock()
    instance.tray = Mock()
    instance.curtain = Mock(visible=False)
    instance.scenery = Mock()
    instance.scenery.isVisible.return_value = True
    instance._scenery_dismissed = False
    instance._discreet_active = True
    instance._mini_before_discreet = False
    visitor = TrackView(2, (0.70, 0.20, 0.82, 0.90), Role.INTRUDER, 0.8)
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    instance._on_snapshot(
        Snapshot(Status.ALERT, frame=frame, tracks=(SELF, visitor), alert_started=True)
    )
    tracks, status = instance.scenery.set_scene.call_args.args
    assert tracks == (SELF, visitor) and status is Status.ALERT
    # Still no camera surface anywhere.
    instance.popup.update_snapshot.assert_not_called()
    assert instance.window.show_snapshot.call_args.args[0].frame is None
    assert instance.engine.preview_wanted is False

    instance._sync_discreet_presentation(settings)
    assert instance.discreet_cue.configure.call_args.args[0] == "none"
    instance._dismiss_scenery()  # put away: the dot is the cue again
    assert instance.discreet_cue.configure.call_args.args[0] == "dot"


def test_real_app_shows_and_removes_the_scenery_with_the_setting(local_app, qtbot) -> None:
    build, path, _started = local_app
    config.save(Settings(mirror_onboarded=True), path)
    instance = build(start_hidden=True)
    qtbot.addWidget(instance.scenery)
    qtbot.addWidget(instance.bubble)
    assert not instance.scenery.isVisible()
    instance.window.update_settings(scenery=True)
    assert config.load(path).scenery is True and config.load(path).discreet is True
    assert instance.scenery.isVisible() and not instance.bubble.isVisible()

    visitor = TrackView(2, (0.70, 0.20, 0.82, 0.90), Role.APPROACHING, 0.8)
    instance._on_snapshot(Snapshot(Status.APPROACHING, tracks=(visitor,), alert_started=True))
    assert instance.scenery.figures[2][2] is Role.APPROACHING

    instance.leave_discreet()
    assert not instance.scenery.isVisible()
    assert config.load(path).scenery is False
