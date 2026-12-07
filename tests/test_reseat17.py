"""A saved seat zone that no longer matches the user must repair itself."""

import pytest

from desk_sentry.detector import Box, Detection
from desk_sentry.people import Level
from desk_sentry.sentry import (
    AWAY_SECONDS,
    RESEAT_SECONDS,
    AlertEngine,
    Policy,
    Role,
    Status,
)
from desk_sentry.tracker import Tracker

W, H = 1280, 720
# Calibrated at the left of the frame; the laptop was then moved, so the user
# now sits at the right and overlaps the saved zone by nothing.
STALE_ZONE = (0.0, 0.3, 0.3, 1.0)
USER = Box(700, 250, 1180, 720)


def det(box: Box, score: float = 0.8) -> Detection:
    return Detection(box, score)


def armed(policy: Policy) -> AlertEngine:
    engine = AlertEngine(policy)
    engine.assess([], -3.0, (W, H))
    return engine


def run(engine, tracker, frames):
    return [engine.assess(tracker.update(dets, now), now, (W, H)) for now, dets in frames]


def test_user_outside_a_stale_zone_is_adopted_after_reseat_seconds() -> None:
    policy = Policy(self_zone=STALE_ZONE)
    engine, tracker = armed(policy), Tracker()
    steps = int((RESEAT_SECONDS + 2.0) / 0.2)
    results = run(engine, tracker, [(i * 0.2, [det(USER)]) for i in range(steps)])

    before = next(r for r, i in zip(results, range(steps), strict=True) if i * 0.2 >= 20.0)
    assert before.status is Status.AWAY  # the silent failure this repairs
    calibrated = [r.calibrated_zone for r in results if r.calibrated_zone is not None]
    assert len(calibrated) == 1  # reported once, so the app saves it once
    assert policy.self_zone == calibrated[0] != STALE_ZONE
    assert results[-1].status is Status.CLEAR
    assert set(results[-1].roles.values()) == {Role.SELF}
    repaired = next(i for i, r in enumerate(results) if r.calibrated_zone is not None)
    assert not any(r.alert_started for r in results[repaired:])


def test_alerts_work_again_after_the_zone_repaired_itself() -> None:
    engine, tracker = armed(Policy(self_zone=STALE_ZONE)), Tracker()
    steps = int((RESEAT_SECONDS + 2.0) / 0.2)
    run(engine, tracker, [(i * 0.2, [det(USER)]) for i in range(steps)])
    t0 = steps * 0.2
    frames = [
        (t0 + i * 0.1, [det(USER), det(Box(100 + 30 * i, 150, 190 + 30 * i, 450))])
        for i in range(6)
    ]
    assert any(r.alert_started for r in run(engine, tracker, frames))


def test_empty_chair_is_never_adopted_as_the_user() -> None:
    policy = Policy(self_zone=STALE_ZONE)
    engine, tracker = armed(policy), Tracker()
    chair = Box(720, 330, 1160, 720)  # large, bottom edge, but a low score
    steps = int((RESEAT_SECONDS * 2) / 0.2)
    results = run(engine, tracker, [(i * 0.2, [det(chair, 0.5)]) for i in range(steps)])
    assert results[-1].status is Status.AWAY
    assert policy.self_zone == STALE_ZONE
    assert all(r.calibrated_zone is None for r in results)


def test_visitor_standing_behind_the_desk_is_not_adopted() -> None:
    policy = Policy(self_zone=(0.25, 0.25, 0.75, 1.0))
    engine, tracker = armed(policy), Tracker()
    visitor = Box(900, 200, 1010, 520)  # not seated: does not reach the bottom edge
    steps = int((AWAY_SECONDS + RESEAT_SECONDS + 5.0) / 0.2)
    results = run(engine, tracker, [(i * 0.2, [det(visitor)]) for i in range(steps)])
    assert results[-1].status is Status.AWAY
    assert policy.self_zone == (0.25, 0.25, 0.75, 1.0)


def test_someone_who_only_just_sat_down_is_not_adopted_yet() -> None:
    policy = Policy(self_zone=STALE_ZONE)
    engine, tracker = armed(policy), Tracker(ttl_seconds=0.3)
    run(engine, tracker, [(i * 0.5, []) for i in range(40)])  # nobody for 20 s: away
    results = run(engine, tracker, [(20.0 + i * 0.2, [det(USER)]) for i in range(50)])  # 10 s
    assert results[-1].status is Status.AWAY
    assert policy.self_zone == STALE_ZONE


def _run_with(engine, tracker, frames, *, label=None, pending=False):
    results = []
    for now, dets in frames:
        tracks = tracker.update(dets, now)
        identities = {t.track_id: label for t in tracks} if label is not None else None
        awaiting = {t.track_id for t in tracks} if pending else None
        results.append(engine.assess(tracks, now, (W, H), identities=identities, awaiting=awaiting))
    return results


@pytest.mark.parametrize("level", [Level.LOW, Level.HIGH])
def test_a_recognised_person_at_the_desk_is_never_adopted(level: Level) -> None:
    # A labelled coworker sitting at the desk while the user is away must keep
    # being treated as who they are, not become "you" (and never be alerted on).
    policy = Policy(self_zone=STALE_ZONE)
    engine, tracker = armed(policy), Tracker()
    steps = int((RESEAT_SECONDS + 10.0) / 0.2)
    results = _run_with(
        engine, tracker, [(i * 0.2, [det(USER)]) for i in range(steps)], label=level
    )
    assert results[-1].status is Status.AWAY
    assert policy.self_zone == STALE_ZONE
    assert all(r.calibrated_zone is None for r in results)


def test_someone_still_being_recognised_is_not_adopted() -> None:
    policy = Policy(self_zone=STALE_ZONE)
    engine, tracker = armed(policy), Tracker()
    steps = int((RESEAT_SECONDS + 5.0) / 0.2)
    results = _run_with(
        engine, tracker, [(i * 0.2, [det(USER)]) for i in range(steps)], pending=True
    )
    assert policy.self_zone == STALE_ZONE
    assert all(r.calibrated_zone is None for r in results)
