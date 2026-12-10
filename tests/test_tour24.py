"""新手教學: a first-time user is walked through the window once, and can replay it."""

import pytest
from PySide6.QtCore import QRect, Qt
from pytestqt.qtbot import QtBot

from desk_sentry import config
from desk_sentry.config import Settings
from desk_sentry.ui.main_window import MainWindow
from test_app_hide04 import app_with
from test_app_review05c import local_app as local_app

pytestmark = pytest.mark.usefixtures("qapp")


def _window(qtbot: QtBot, seen: list[Settings] | None = None, **settings) -> MainWindow:
    window = MainWindow(Settings(**settings), (seen if seen is not None else []).append)
    qtbot.addWidget(window)
    window.resize(1180, 720)
    window.show()
    return window


def test_tour_does_not_start_by_itself_when_a_window_is_built(qtbot: QtBot) -> None:
    window = _window(qtbot)
    assert not window.tour.running and not window.tour.isVisible()


def test_tour_walks_every_step_opens_the_right_page_and_records_completion(
    qtbot: QtBot,
) -> None:
    seen: list[Settings] = []
    finished: list[bool] = []
    window = _window(qtbot, seen)
    window.on_tour_finished = finished.append
    window.start_tour()
    tour = window.tour
    assert tour.running and tour.isVisible() and tour.geometry() == window._root.rect()
    assert tour.progress.text() == "新手教學 1 / 7"
    assert not tour.back_button.isVisible() and tour.skip_button.isVisible()

    pages = []
    for index in range(7):
        assert tour.index == index
        assert tour.title.text() and tour.body.text()
        pages.append(window.current_page)
        # The card is always fully inside the window, wherever its target is.
        assert tour.rect().contains(tour.card.geometry()), index
        if tour._hole is not None:
            assert not tour._hole.intersects(tour.card.geometry()) or index == 1
        if index == 6:
            assert tour.next_button.text() == "開始使用" and not tour.skip_button.isVisible()
        tour.next_button.click()
    assert pages == [
        "overview",
        "overview",
        "overview",
        "alerts",
        "detection",
        "privacy",
        "overview",
    ]
    assert not tour.running and not tour.isVisible()
    assert finished == [True]
    assert seen[-1].tour_done is True
    assert window.current_page == "overview"


def test_each_pointed_step_highlights_something_that_is_on_screen(qtbot: QtBot) -> None:
    window = _window(qtbot)
    window.start_tour()
    tour = window.tour
    assert tour._hole is None  # the welcome card has no target
    for index in range(1, 7):
        tour.next()
        assert tour._hole is not None and not tour._hole.isEmpty(), index
        assert tour.rect().contains(tour._hole), index
    tour.grab()  # paints the dimmed layer and the cut-out without error


def test_tour_can_be_skipped_and_stepped_back_with_the_keyboard(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    finished: list[bool] = []
    window = _window(qtbot, seen)
    window.on_tour_finished = finished.append
    window.start_tour()
    tour = window.tour
    qtbot.keyClick(tour, Qt.Key.Key_Right)
    qtbot.keyClick(tour, Qt.Key.Key_Return)
    assert tour.index == 2
    qtbot.keyClick(tour, Qt.Key.Key_Left)
    assert tour.index == 1 and tour.back_button.isVisible()
    qtbot.keyClick(tour, Qt.Key.Key_Escape)
    assert not tour.running and finished == [False]
    assert seen[-1].tour_done is True  # skipping also means: do not show it again


def test_clicking_the_dimmed_window_changes_nothing_underneath(qtbot: QtBot) -> None:
    seen: list[Settings] = []
    window = _window(qtbot, seen)
    window.start_tour()
    window.tour.next()
    window.tour.next()  # the status button is highlighted
    centre = window.arm_button.mapTo(window._root, window.arm_button.rect().center())
    qtbot.mouseClick(window.tour, Qt.MouseButton.LeftButton, pos=centre)
    assert seen == []  # monitoring was not paused through the overlay
    assert window.tour.running and window.tour.index == 2


def test_tour_card_stays_inside_a_small_window_and_follows_resizes(qtbot: QtBot) -> None:
    window = _window(qtbot)
    window.resize(640, 420)  # the smallest size the window allows
    window.start_tour()
    tour = window.tour
    for _ in range(7):
        assert tour.rect().contains(tour.card.geometry())
        tour.next()
    window.start_tour()
    tour.next()
    before = QRect(tour.card.geometry())
    window.resize(1180, 720)
    qtbot.waitUntil(lambda: tour.geometry() == window._root.rect(), timeout=1000)
    assert tour.rect().contains(tour.card.geometry()) and tour.card.geometry() != before


def test_tour_can_be_replayed_from_the_system_page(qtbot: QtBot) -> None:
    window = _window(qtbot, tour_done=True)
    assert window.page_of(window.replay_tour_button) == "system"
    window.show_page("system")
    window.replay_tour_button.click()
    assert window.tour.running and window.current_page == "overview"
    window.replay_tour_button.click()  # already running: nothing restarts
    assert window.tour.index == 0


def test_tour_text_makes_the_privacy_promise_and_says_how_to_find_it_again(
    qtbot: QtBot,
) -> None:
    window = _window(qtbot)
    steps = window._tour_steps()
    assert "不錄影、不上傳" in steps[0].body
    assert "點一下畫面中的自己" in steps[1].body
    assert "再看一次" in steps[-1].body and "通知區" in steps[-1].body
    assert all(len(step.body) <= 80 for step in steps)  # short enough to actually read


def test_settings_remember_the_tour(tmp_path) -> None:
    path = tmp_path / "settings.json"
    assert Settings().tour_done is False
    config.save(Settings(tour_done=True), path)
    assert config.load(path).tour_done is True
    assert Settings(tour_done="yes").normalized().tour_done is False  # type: ignore[arg-type]


def test_app_starts_the_tour_only_the_first_time_and_never_in_discreet_mode() -> None:
    for settings, expected in (
        (Settings(), True),
        (Settings(tour_done=True), False),
        (Settings(discreet=True), False),
        (Settings(discreet=True, disguise=True), False),
    ):
        instance = app_with(settings)
        instance.window.isVisible.return_value = False
        instance.window.screen.return_value.availableGeometry.return_value = QRect(0, 0, 1920, 1040)
        instance.show_window()
        assert instance.window.start_tour.called is expected, settings


def test_real_app_runs_the_tour_once(local_app, qtbot) -> None:
    build, path, _started = local_app
    config.save(Settings(mirror_onboarded=True), path)
    instance = build(start_hidden=True)
    instance.show_window()
    assert instance.window.tour.running
    instance.window.tour.skip()
    assert config.load(path).tour_done is True
    instance.window.hide()
    instance.show_window()
    assert not instance.window.tour.running


def _spy(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> list:
    shown: list = []
    original = window.mirror.set_snapshot

    def record(snapshot) -> None:
        shown.append(snapshot)
        original(snapshot)

    monkeypatch.setattr(window.mirror, "set_snapshot", record)
    return shown


def test_no_camera_picture_is_shown_while_the_tour_runs(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    from desk_sentry.engine import Snapshot, TrackView
    from desk_sentry.sentry import Role, Status
    from desk_sentry.ui.tour import SAMPLE_SIZE

    window = _window(qtbot)
    shown = _spy(window, monkeypatch)
    live = np.full((90, 160, 3), 200, dtype=np.uint8)
    visitor = TrackView(7, (0.6, 0.1, 0.8, 0.9), Role.APPROACHING, 0.9)

    window.start_tour()
    # The stand-in is a drawing: one silhouette marked as the user, nobody else.
    sample = shown[-1]
    assert sample.frame is not None and sample.frame.shape == (SAMPLE_SIZE[1], SAMPLE_SIZE[0], 3)
    assert [track.role for track in sample.tracks] == [Role.SELF]
    assert sample.status is Status.CLEAR

    count = len(shown)
    for _ in range(3):  # live frames keep arriving from the engine
        window.show_snapshot(Snapshot(Status.APPROACHING, frame=live, tracks=(visitor,)))
    assert len(shown) == count  # none of them reached the screen
    assert all(snapshot.frame is not live for snapshot in shown)
    assert window.arm_button._status is Status.CLEAR  # nor did the status light react

    for _ in range(7):
        window.tour.next()
    assert not window.tour_running
    # The moment it ends, the latest real picture takes over.
    assert shown[-1].frame is live and shown[-1].tracks == (visitor,)
    window.show_snapshot(Snapshot(Status.CLEAR, frame=live))
    assert shown[-1].frame is live


def test_ending_the_tour_without_a_live_frame_does_not_leave_the_drawing_up(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from desk_sentry.engine import Snapshot
    from desk_sentry.sentry import Status

    window = _window(qtbot)
    window.show_snapshot(Snapshot(Status.PAUSED))
    shown = _spy(window, monkeypatch)
    window.start_tour()
    window.tour.skip()
    assert shown[-1].frame is None and shown[-1].status is Status.PAUSED


def test_step_two_says_the_picture_is_an_illustration(qtbot: QtBot) -> None:
    window = _window(qtbot)
    step = window._tour_steps()[1]
    assert "示意圖" in step.body and "教學結束" in step.body


def test_nothing_pops_up_flashes_or_beeps_while_the_tour_is_on_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np

    from desk_sentry import actions
    from desk_sentry.engine import Snapshot
    from desk_sentry.people import Level
    from desk_sentry.sentry import Status

    monkeypatch.setattr("desk_sentry.app.time.monotonic", lambda: 0.0)
    frame = np.full((24, 32, 3), 200, dtype=np.uint8)
    alert = Snapshot(Status.ALERT, frame=frame, alert_started=True, alert_level=Level.HIGH)
    for touring, expected in ((True, 0), (False, 1)):
        sound = []
        monkeypatch.setattr(actions, "play_alert_sound", lambda sound=sound: sound.append(1))
        instance = app_with(Settings(show_mirror=True, mirror_onboarded=True))
        instance.window.tour_running = touring
        instance._on_snapshot(alert)
        assert instance.popup.update_snapshot.call_count == expected
        assert instance.flash.flash.call_count == expected
        assert len(sound) == expected
