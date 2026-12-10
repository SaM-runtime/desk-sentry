"""The user can reconnect the camera now instead of waiting out the retry delay."""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from desk_sentry.config import Settings
from desk_sentry.engine import (
    CAMERA_FATAL_RETRY_INITIAL,
    CAMERA_OPEN_GRACE,
    Engine,
    Snapshot,
    _LoopState,
)
from desk_sentry.sentry import Status
from desk_sentry.ui.main_window import MainWindow
from test_engine16 import CameraStub, Detector


def _engine(factory) -> Engine:
    return Engine(
        Detector(), Settings(exclude_self=False), lambda _snapshot: None, camera_factory=factory
    )


def _opened_a_while_ago(engine: Engine) -> None:
    engine._camera_started_at -= CAMERA_OPEN_GRACE + 1.0


def test_retry_reopens_at_once_after_a_fatal_camera_error(monkeypatch) -> None:
    created: list[CameraStub] = []

    def factory(index: int) -> CameraStub:
        camera = CameraStub(index, fatal=not created)
        created.append(camera)
        return camera

    engine = _engine(factory)
    state = _LoopState()
    engine._step(state)  # the first camera dies: the engine now waits >= 30 s
    monkeypatch.setattr(engine._wake, "wait", lambda _timeout: True)
    engine._step(state)
    assert len(created) == 1

    engine._wake.clear()
    engine.retry_camera()
    assert engine._wake.is_set()
    engine._step(state)

    assert len(created) == 2 and engine._camera is created[1]
    assert engine._camera_retry_delay == CAMERA_FATAL_RETRY_INITIAL


def test_retry_replaces_a_camera_that_is_waiting_to_reconnect() -> None:
    created: list[CameraStub] = []
    stopped: list[CameraStub] = []

    class Stub(CameraStub):
        def stop(self) -> None:
            stopped.append(self)

    def factory(index: int) -> CameraStub:
        camera = Stub(index, frame=False)
        created.append(camera)
        return camera

    engine = _engine(factory)
    state = _LoopState()
    engine._step(state)
    assert len(created) == 1 and not stopped
    _opened_a_while_ago(engine)

    engine.retry_camera()
    engine._step(state)

    assert stopped == [created[0]]
    assert len(created) == 2 and engine._camera is created[1]


def test_retry_replaces_a_connected_camera_that_stopped_delivering_frames() -> None:
    created: list[CameraStub] = []
    stopped: list[CameraStub] = []
    shown: list[Status] = []

    class Frozen(CameraStub):
        def __init__(self, index: int) -> None:
            super().__init__(index, frame=False)
            self.connected = True  # a hung driver never reports the loss
            self.last_frame_at = time.monotonic() - 10.0

        def stop(self) -> None:
            stopped.append(self)

    def factory(index: int) -> CameraStub:
        camera = Frozen(index)
        created.append(camera)
        return camera

    engine = Engine(
        Detector(),
        Settings(exclude_self=False),
        lambda snapshot: shown.append(snapshot.status),
        camera_factory=factory,
    )
    state = _LoopState()
    engine._step(state)
    assert shown[-1] is Status.NO_CAMERA  # the screen that offers 立即重試
    _opened_a_while_ago(engine)

    engine.retry_camera()
    engine._step(state)

    assert stopped == [created[0]]
    assert len(created) == 2 and engine._camera is created[1]


def test_retry_leaves_a_working_camera_alone() -> None:
    created: list[CameraStub] = []
    stopped: list[CameraStub] = []

    class Stub(CameraStub):
        def stop(self) -> None:
            stopped.append(self)

    def factory(index: int) -> CameraStub:
        camera = Stub(index, frame=True)
        created.append(camera)
        return camera

    engine = _engine(factory)
    state = _LoopState()
    engine._step(state)
    _opened_a_while_ago(engine)
    engine.retry_camera()
    engine._step(state)

    assert len(created) == 1 and not stopped
    assert not engine._retry_requested.is_set()


def test_retry_leaves_a_camera_that_is_still_opening_alone() -> None:
    # A new camera shows 找不到攝影機 within 0.5 s while WinRT is still opening it;
    # a click then must not throw that open away and start over.
    created: list[CameraStub] = []
    stopped: list[CameraStub] = []

    class Stub(CameraStub):
        def stop(self) -> None:
            stopped.append(self)

    def factory(index: int) -> CameraStub:
        camera = Stub(index, frame=False)  # not connected yet
        created.append(camera)
        return camera

    engine = _engine(factory)
    state = _LoopState()
    engine._step(state)
    engine.retry_camera()
    engine._step(state)

    assert len(created) == 1 and not stopped
    assert not engine._retry_requested.is_set()  # consumed, not queued for later


def test_no_camera_screen_offers_retry_and_only_there(qtbot) -> None:
    window = MainWindow(Settings(), lambda _settings: None)
    qtbot.addWidget(window)
    window.resize(1180, 640)
    window.show()
    requests: list[bool] = []
    window.on_retry_camera = lambda: requests.append(True)

    window.show_snapshot(Snapshot(Status.NO_CAMERA))
    window.mirror.grab()  # paint, so the button has a place
    rect = window.mirror.retry_rect
    assert rect.isValid() and not window.mirror.resume_rect.isValid()
    QTest.mouseClick(window.mirror, Qt.MouseButton.LeftButton, pos=QPointF(rect.center()).toPoint())
    assert requests == [True]

    for status in (Status.PAUSED, Status.ERROR):
        window.show_snapshot(Snapshot(status))
        window.mirror.grab()
        assert not window.mirror.retry_rect.isValid()
    window.allow_close = True
    window.close()
