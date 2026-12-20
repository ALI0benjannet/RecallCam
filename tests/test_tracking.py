"""P08 ByteTrack: assignment, Kalman filter, identity continuity and checkpoint resume."""

import itertools
import json
import random

import pytest

from recallcam_worker.tracking import (
    ByteTracker,
    KalmanFilter,
    TrackerSettings,
    TrackInput,
    iou,
    linear_assignment,
)

SETTINGS = TrackerSettings()


def box(cx, cy, w=0.08, h=0.25):
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def person(key, cx, cy=0.5, score=0.9, cls="person"):
    return TrackInput(key, cls, score, box(cx, cy))


def run(tracker, frames, start=0):
    """Map each frame's detection keys to track IDs (confirmed assignments only)."""
    history = []
    for offset, detections in enumerate(frames):
        result = tracker.update(start + offset, detections)
        history.append({a.key: a.track_id for a in result if a.confirmed})
    return history


@pytest.mark.parametrize("seed", range(20))
def test_assignment_is_optimal_against_brute_force(seed):
    rng = random.Random(seed)
    rows, columns = rng.randint(1, 5), rng.randint(1, 5)
    cost = [[rng.random() for _ in range(columns)] for _ in range(rows)]
    matches, _, _ = linear_assignment(cost, 10, columns)
    size = min(rows, columns)
    best = min(
        sum(cost[r][c] for r, c in zip(chosen_rows, chosen_columns, strict=True))
        for chosen_rows in itertools.permutations(range(rows), size)
        for chosen_columns in itertools.combinations(range(columns), size)
    )
    assert sum(cost[r][c] for r, c in matches) == pytest.approx(best)
    assert len(matches) == min(rows, columns)


def test_assignment_rejects_pairs_above_the_gate():
    matches, free_rows, free_columns = linear_assignment([[0.1, 0.95], [0.9, 0.97]], 0.8, 2)
    assert matches == [(0, 0)]
    assert free_rows == [1] and free_columns == [1]
    # No existing tracks: every detection stays unmatched (and can start a track).
    assert linear_assignment([], 0.8, 3) == ([], [], [0, 1, 2])
    with pytest.raises(ValueError):
        linear_assignment([[0.1]], 0.8, 2)


def test_kalman_learns_constant_velocity():
    kalman = KalmanFilter()
    mean, covariance = kalman.initiate([0.1, 0.5, 0.3, 0.25])
    for step in range(1, 15):
        mean, covariance = kalman.predict(mean, covariance)
        mean, covariance = kalman.update(mean, covariance, [0.1 + 0.02 * step, 0.5, 0.3, 0.25])
    predicted, _ = kalman.predict(mean, covariance)
    assert predicted[0] == pytest.approx(0.1 + 0.02 * 15, abs=0.003)
    assert predicted[4] == pytest.approx(0.02, abs=0.002)


def test_iou():
    assert iou((0, 0, 1, 1), (0, 0, 1, 1)) == 1
    assert iou((0, 0, 1, 1), (2, 2, 3, 3)) == 0
    assert iou((0, 0, 2, 1), (1, 0, 3, 1)) == pytest.approx(1 / 3)


def test_new_tracks_need_a_second_frame_except_on_the_first_frame():
    tracker = ByteTracker(SETTINGS, 5)
    first = tracker.update(0, [person(0, 0.2)])
    assert first[0].confirmed and first[0].newly_confirmed
    second = tracker.update(1, [person(0, 0.21), person(1, 0.7)])
    late = next(a for a in second if a.key == 1)
    assert not late.confirmed  # appears after the first frame: tentative
    third = tracker.update(2, [person(0, 0.22), person(1, 0.7)])
    late = next(a for a in third if a.key == 1)
    assert late.confirmed and late.newly_confirmed


def test_unmatched_tentative_tracks_and_low_scores_never_create_tracks():
    tracker = ByteTracker(SETTINGS, 5)
    tracker.update(0, [])
    assert not [a for a in tracker.update(1, [person(0, 0.5)]) if a.confirmed]
    tracker.update(2, [])  # the tentative track gets no second detection
    assert tracker.tracks == []
    assert tracker.update(3, [person(0, 0.5, score=0.55)]) == []  # below new-track threshold


def test_crossing_people_keep_their_identities():
    frames = [[person(0, 0.1 + 0.04 * k), person(1, 0.9 - 0.04 * k, cy=0.55)] for k in range(21)]
    history = run(ByteTracker(SETTINGS, 5), frames)
    left_to_right = {h[0] for h in history}
    right_to_left = {h[1] for h in history}
    assert len(left_to_right) == 1 and len(right_to_left) == 1
    assert left_to_right != right_to_left


def test_low_score_detection_keeps_an_occluded_track():
    frames = [[person(0, 0.2 + 0.02 * k)] for k in range(5)]
    frames += [[person(0, 0.3 + 0.02 * k, score=0.3)] for k in range(3)]  # partly occluded
    frames += [[person(0, 0.36 + 0.02 * k)] for k in range(3)]
    history = run(ByteTracker(SETTINGS, 5), frames)
    assert {h[0] for h in history} == {0}


def test_short_disappearance_is_bridged_long_one_starts_a_new_track():
    tracker = ByteTracker(SETTINGS, 5)  # 3 s buffer = 15 frames at 5 FPS
    run(tracker, [[person(0, 0.5)] for _ in range(5)])
    gap_history = run(tracker, [[person(0, 0.5)] for _ in range(3)], start=15)
    assert {h[0] for h in gap_history} == {0}
    assert tracker.drain_removed() == []
    run(tracker, [[]], start=40)  # 22 frames after the last match: expired
    assert tracker.drain_removed() == [0]
    later = run(tracker, [[person(0, 0.5)] for _ in range(3)], start=41)
    assert later[-1][0] == 1


def test_classes_never_share_a_track():
    frames = [[person(0, 0.5), person(1, 0.5, cls="backpack")] for _ in range(4)]
    history = run(ByteTracker(SETTINGS, 5), frames)
    assert history[-1][0] != history[-1][1]
    assert {h[0] for h in history} == {0} and {h[1] for h in history} == {1}


def test_frames_must_increase():
    tracker = ByteTracker(SETTINGS, 5)
    tracker.update(3, [])
    with pytest.raises(ValueError):
        tracker.update(3, [])


def test_state_round_trip_reproduces_an_uninterrupted_run():
    rng = random.Random(7)
    frames = []
    for k in range(60):
        dets = []
        for key, (start, speed) in enumerate([(0.1, 0.012), (0.8, -0.01), (0.4, 0.004)]):
            if (key == 2 and 20 <= k < 26) or rng.random() < 0.05:
                continue  # occlusion and random misses
            dets.append(person(key, start + speed * k, score=rng.uniform(0.35, 0.95)))
        frames.append(dets)
    reference = ByteTracker(SETTINGS, 5)
    expected = [reference.update(k, f) for k, f in enumerate(frames)]

    resumed, actual = ByteTracker(SETTINGS, 5), []
    for k, f in enumerate(frames):
        if k in (17, 31, 44):  # checkpoint through JSON, as the stage manifest does
            resumed = ByteTracker.from_state(json.loads(json.dumps(resumed.to_state())), SETTINGS)
        actual.append(resumed.update(k, f))
    assert actual == expected
    assert resumed.finish() == reference.finish()


def test_state_rejects_changed_settings():
    state = ByteTracker(SETTINGS, 5).to_state()
    with pytest.raises(ValueError):
        ByteTracker.from_state(state, TrackerSettings(lost_seconds=9))
