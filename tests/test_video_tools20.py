"""Developer tools: replay a video file through the engine, build the README demo."""

import importlib.util
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from desk_sentry.config import Settings
from desk_sentry.detector import Box, Detection
from desk_sentry.sentry import Role, Status

TOOLS = Path(__file__).parents[1] / "tools"


def _load(name: str):
    sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _clip(path: Path, frames: int = 12, fps: float = 24.0) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (160, 120))
    assert writer.isOpened()
    for index in range(frames):
        writer.write(np.full((120, 160, 3), index * 10 % 250, dtype=np.uint8))
    writer.release()
    return path


def test_file_camera_plays_every_frame_in_real_time_then_finishes(tmp_path) -> None:
    replay = _load("video_replay")
    camera = replay.FileCamera(_clip(tmp_path / "clip.avi"), loops=2)
    assert (camera.width, camera.height, camera.frame_count) == (160, 120, 12)
    assert camera.duration == pytest.approx(1.0)
    seq, seen = 0, 0
    camera.start()
    try:
        while not camera.finished.is_set() or seen < 24:
            new_seq, frame = camera.latest(seq, 0.5)
            if frame is None:
                break
            assert frame.shape == (120, 160, 3)
            seen += new_seq - seq
            seq = new_seq
    finally:
        camera.stop()
    assert seen == 24 and camera.connected


def test_file_camera_rejects_a_missing_file(tmp_path) -> None:
    replay = _load("video_replay")
    with pytest.raises(OSError):
        replay.FileCamera(tmp_path / "nope.mp4")


def test_replay_runs_the_real_engine_and_summarises_numbers_only(tmp_path, monkeypatch) -> None:
    replay = _load("video_replay")

    class Detector:
        def __init__(self, _model: Path) -> None:
            pass

        def detect(self, frame, score_threshold: float = 0.4):
            return [Detection(Box(100, 10, 150, 118), 0.9)]

    monkeypatch.setattr(replay, "PersonDetector", Detector)
    result = replay.replay(
        _clip(tmp_path / "clip.avi", frames=36),
        Settings(armed=True, exclude_self=False, show_mirror=False, sound=False).normalized(),
    )
    summary = result.summary()
    assert summary["video"] == "clip.avi" and summary["resolution"] == "160x120"
    assert summary["snapshots"] > 0 and summary["first_person_seen_at_s"] is not None
    assert summary["max_tracks_at_once"] == 1
    assert all(snap.frame is None for _t, snap in result.snapshots)  # no pictures kept
    import json

    json.dumps(summary)  # plain numbers and strings only


def test_demo_script_is_one_approach_and_boxes_follow_the_drawn_walker() -> None:
    demo = _load("make_demo")
    statuses = [demo.beat(t / 10).status for t in range(0, 56)]
    order = [s for index, s in enumerate(statuses) if index == 0 or s is not statuses[index - 1]]
    assert order == [
        Status.CLEAR,
        Status.WATCHING,
        Status.ALERT,
        Status.APPROACHING,
        Status.ALERT,
        Status.CLEAR,
    ]
    quiet = demo.snapshot(demo.beat(0.0))
    assert [track.role for track in quiet.tracks] == [Role.SELF]
    near = demo.snapshot(demo.beat(3.5))
    walker = near.tracks[1]
    assert walker.role is Role.APPROACHING and near.frame.shape == (demo.SCENE_H, demo.SCENE_W, 3)
    # The walker is darker than the wall: the box must sit on the drawn figure.
    x = int((walker.box[0] + walker.box[2]) / 2 * demo.SCENE_W)
    y = int((walker.box[1] + walker.box[3]) / 2 * demo.SCENE_H)
    assert near.frame[y, x].mean() < quiet.frame[y, x].mean() - 15


def test_readme_demo_assets_exist_and_are_small() -> None:
    root = Path(__file__).parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    for line in readme.splitlines():
        if "](docs/" in line:
            for part in line.split("](docs/")[1:]:
                asset = root / "docs" / part.split(")")[0]
                assert asset.is_file(), asset
                # Screenshots stay small; the animation carries real footage.
                limit = 6_000_000 if asset.suffix == ".webp" else 1_000_000
                assert asset.stat().st_size < limit, asset
    # The animation says where its picture comes from and that the boxes are real.
    assert "Pexels" in readme and "實際偵測結果" in readme
    notices = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "cottonbro studio" in notices and "pexels.com/license" in notices


def test_real_demo_timeline_is_the_engines_own_snapshots_resampled(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from desk_sentry.engine import Snapshot

    demo = _load("make_demo")
    replay = _load("video_replay")
    frame = np.zeros((4, 4, 3), dtype=np.uint8)
    clear = Snapshot(Status.CLEAR, frame=frame)
    alert = Snapshot(Status.ALERT, frame=frame)
    near = Snapshot(Status.APPROACHING, frame=frame)
    blind = Snapshot(Status.PAUSED)  # no picture yet: never shown
    seen: list[tuple[Path, bool]] = []

    def fake_replay(video, settings, *, keep_frames=False, **_kwargs):
        seen.append((video, keep_frames))
        assert settings.exclude_self is False  # stock footage has no seated user
        return SimpleNamespace(snapshots=[(0.0, blind), (0.05, clear), (0.32, alert), (0.9, near)])

    monkeypatch.setattr(replay, "replay", fake_replay)
    clip = tmp_path / "clip.mp4"
    timeline = demo.real_timeline(clip)
    assert seen == [(clip, True)]
    # 10 frames a second up to the last snapshot, each the newest one by then.
    assert len(timeline) == 9
    assert [snap.status for snap in timeline] == [Status.CLEAR] * 4 + [Status.ALERT] * 5
    assert all(snap in (clear, alert, near) for snap in timeline)  # nothing invented

    monkeypatch.setattr(replay, "replay", lambda *a, **k: SimpleNamespace(snapshots=[(0.0, blind)]))
    with pytest.raises(RuntimeError):
        demo.real_timeline(clip)


def test_a_clip_too_short_for_the_demo_says_so(monkeypatch, tmp_path) -> None:
    from desk_sentry.engine import Snapshot

    demo = _load("make_demo")
    few = [Snapshot(Status.CLEAR, frame=np.zeros((4, 4, 3), dtype=np.uint8))] * 20  # 2 s
    monkeypatch.setattr(demo, "real_timeline", lambda _video: few)
    with pytest.raises(ValueError, match="at least 3 s"):
        demo.build_real(tmp_path / "short.mp4")


def test_replay_without_the_model_names_the_fix(monkeypatch, tmp_path) -> None:
    replay = _load("video_replay")
    monkeypatch.setattr(replay, "MODEL", tmp_path / "missing.onnx")
    with pytest.raises(FileNotFoundError, match="fetch_model.py"):
        replay.replay(tmp_path / "clip.avi", Settings())
