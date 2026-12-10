"""Run the real detection engine on a video file instead of a camera.

The file stands in for the webcam: frames are published at the clip's own
frame rate and the engine picks up the latest one, exactly as it does live.
Detector, tracker, seat calibration and alert rules are the shipped ones.

Usage: python tools/video_replay.py <video> [<video> ...] [--sensitivity medium]
           [--exclude-self] [--loops 1] [--json report.json]

Nothing is uploaded and no frame is written to disk; the report holds numbers
only (times, statuses, roles, box sizes, scores).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from desk_sentry.config import SENSITIVITY, Settings  # noqa: E402
from desk_sentry.detector import Image, PersonDetector  # noqa: E402
from desk_sentry.engine import Engine, Snapshot  # noqa: E402
from desk_sentry.sentry import Role, Status  # noqa: E402

MODEL = Path(__file__).resolve().parents[1] / "models" / "object_detection_nanodet_2022nov.onnx"
ALERTING = (Status.ALERT, Status.APPROACHING)


class FileCamera:
    """A CameraSource that plays a video file in real time."""

    backend_name = "exclusive"
    backend_detail = ""
    subtype = "file"

    def __init__(self, path: Path, *, loops: int = 1, mirror_source: bool = False) -> None:
        self.index = 0
        self.connected = False
        self.path = path
        self.loops = max(1, loops)
        self.mirror_source = mirror_source
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            raise OSError(f"cannot open video: {path}")
        self.nominal_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0) or 24.0
        self.fps = self.nominal_fps
        self.width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        capture.release()
        self.finished = threading.Event()
        self._lock = threading.Condition()
        self._seq = 0
        self._frame: Image | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def duration(self) -> float:
        return self.loops * self.frame_count / self.nominal_fps

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="file-camera", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def latest(self, after_seq: int, timeout: float) -> tuple[int, Image | None]:
        with self._lock:
            if self._seq <= after_seq and not self._stop.is_set():
                self._lock.wait(timeout)
            if self._seq <= after_seq:
                return after_seq, None
            return self._seq, self._frame

    def _run(self) -> None:
        interval = 1.0 / self.nominal_fps
        started = time.monotonic()
        shown = 0
        for _ in range(self.loops):
            capture = cv2.VideoCapture(str(self.path))
            try:
                while not self._stop.is_set():
                    ok, frame = capture.read()
                    if not ok or frame is None:
                        break
                    if self.mirror_source:
                        frame = cv2.flip(frame, 1)
                    with self._lock:
                        self._frame = np.ascontiguousarray(frame)
                        self._seq += 1
                        self.connected = True
                        self._lock.notify_all()
                    shown += 1
                    # Real-time pacing: a slow decode never speeds the clip up.
                    delay = started + shown * interval - time.monotonic()
                    if delay > 0:
                        self._stop.wait(delay)
            finally:
                capture.release()
        self.finished.set()


@dataclass
class Replay:
    path: Path
    duration: float
    width: int
    height: int
    snapshots: list[tuple[float, Snapshot]] = field(default_factory=list)

    def summary(self) -> dict[str, object]:
        analysed = [(t, s) for t, s in self.snapshots if s.status is not Status.PAUSED]
        seconds: Counter[str] = Counter()
        for (t, snap), (t_next, _next) in zip(analysed, analysed[1:], strict=False):
            seconds[snap.status.name] += t_next - t
        roles: Counter[str] = Counter()
        tracks: set[int] = set()
        tallest = 0.0
        for _t, snap in analysed:
            for track in snap.tracks:
                tracks.add(track.track_id)
                roles[track.role.name] += 1
                if track.role is not Role.SELF:
                    tallest = max(tallest, track.box[3] - track.box[1])
        alerts = [round(t, 2) for t, snap in analysed if snap.alert_started]
        first_person = next((round(t, 2) for t, s in analysed if s.people or s.tracks), None)
        latency = [s.latency_ms for _t, s in analysed if s.latency_ms > 0]
        analysis = [s.analysis_fps for _t, s in analysed if s.analysis_fps > 0]
        return {
            "video": self.path.name,
            "resolution": f"{self.width}x{self.height}",
            "duration_s": round(self.duration, 1),
            "snapshots": len(analysed),
            "seconds_by_status": {k: round(v, 1) for k, v in sorted(seconds.items())},
            "alerts_started_at_s": alerts,
            "first_person_seen_at_s": first_person,
            "distinct_tracks": len(tracks),
            # Every tracked person, the user included when a seat is calibrated.
            "max_tracks_at_once": max((len(s.tracks) for _t, s in analysed), default=0),
            "tallest_other_person_frame_share": round(tallest, 3),
            "role_observations": dict(sorted(roles.items())),
            "median_latency_ms": round(float(np.median(latency)), 1) if latency else None,
            "median_analysis_fps": round(float(np.median(analysis)), 1) if analysis else None,
            "seat_calibrated": any(s.self_zone is not None for _t, s in analysed),
        }


def replay(
    path: Path,
    settings: Settings,
    *,
    loops: int = 1,
    mirror_source: bool = False,
    keep_frames: bool = False,
) -> Replay:
    """Play ``path`` through the engine and return every snapshot it produced."""

    camera = FileCamera(path, loops=loops, mirror_source=mirror_source)
    result = Replay(path, camera.duration, camera.width, camera.height)
    started = time.monotonic()

    def collect(snapshot: Snapshot) -> None:
        result.snapshots.append((time.monotonic() - started, snapshot))

    engine = Engine(
        PersonDetector(MODEL), settings, on_snapshot=collect, camera_factory=lambda _index: camera
    )
    engine.preview_wanted = keep_frames
    engine.start()
    try:
        camera.finished.wait(timeout=camera.duration + 30)
        time.sleep(0.5)  # let the last frames be analysed
    finally:
        engine.stop()
    return result


def _settings(args: argparse.Namespace) -> Settings:
    return Settings(
        armed=True,
        sensitivity=args.sensitivity,
        exclude_self=args.exclude_self,
        alert_far_passersby=args.far_passersby,
        show_mirror=False,
        edge_flash=False,
        sound=False,
    ).normalized()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("videos", nargs="+", type=Path)
    parser.add_argument("--sensitivity", choices=sorted(SENSITIVITY), default="medium")
    parser.add_argument(
        "--exclude-self",
        action="store_true",
        help="treat the largest seated person as the user (the app's default)",
    )
    parser.add_argument("--far-passersby", action="store_true")
    parser.add_argument("--loops", type=int, default=1)
    parser.add_argument("--json", type=Path, default=None, help="write the summaries here")
    args = parser.parse_args(argv)
    if not MODEL.is_file():
        print(f"model missing: {MODEL}\nrun: python tools/fetch_model.py", file=sys.stderr)
        return 2
    summaries = []
    for video in args.videos:
        summary = replay(video, _settings(args), loops=args.loops).summary()
        summary["sensitivity"] = args.sensitivity
        summary["exclude_self"] = args.exclude_self
        summaries.append(summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
