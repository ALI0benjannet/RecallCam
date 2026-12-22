"""P08 engine on a rendered synthetic scene with an oracle detector (no model weights).

A person (red top, blue trousers) carrying a green backpack walks across the frame past a
parked white car, leaves, and the recording continues. The oracle returns the true boxes
with small jitter, a missed frame and a spurious one-frame detection.
"""

import json
import math
import random
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from recallcam_shared.contracts.enums import Colour, ObjectClass
from recallcam_shared.contracts.perception import Track
from recallcam_shared.contracts.preparation import FrameReference
from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_worker.perception import (
    PerceptionEngine,
    PerceptionError,
    PerceptionSettings,
    RawDetection,
)
from recallcam_worker.preparation import CVFrame

VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
WIDTH, HEIGHT, FPS = 160, 120, 5
MODEL = ModelSettings(model_id="oracle-detector", model_version="test/1")
SETTINGS = PerceptionSettings(min_attribute_height_px=10)

RED, BLUE, GREEN, WHITE, ASPHALT = (
    (200, 20, 25),
    (25, 60, 200),
    (30, 160, 50),
    (240, 240, 235),
    (90, 90, 90),
)
CAR = (0.62, 0.55, 0.95, 0.95)
PERSON_FRAMES = range(0, 31)  # walks for six seconds, then leaves the frame
TOTAL = 60


def person_box(k):
    x = 0.05 + 0.017 * k
    return (x, 0.25, x + 0.1, 0.85)


def bag_box(k):
    x1, _, x2, _ = person_box(k)
    return (x2 - 0.04, 0.5, x2 + 0.03, 0.68)


def render(k):
    pixels = [list(ASPHALT) * WIDTH for _ in range(HEIGHT)]

    def paint(box, colour, y_from=0.0, y_to=1.0):
        x1, y1, x2, y2 = box
        top, bottom = y1 + (y2 - y1) * y_from, y1 + (y2 - y1) * y_to
        for y in range(int(top * HEIGHT), int(bottom * HEIGHT)):
            for x in range(int(x1 * WIDTH), int(x2 * WIDTH)):
                pixels[y][3 * x : 3 * x + 3] = colour

    paint(CAR, WHITE)
    if k in PERSON_FRAMES:
        paint(person_box(k), RED, 0.0, 0.5)
        paint(person_box(k), BLUE, 0.5, 1.0)
        paint(bag_box(k), GREEN)
    return b"".join(bytes(row) for row in pixels)


def frame(k) -> CVFrame:
    reference = FrameReference(
        producer_version="p06-test",
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        frame_id=UUID(int=k + 1),
        t=k / FPS,
        t_abs=START + timedelta(seconds=k / FPS),
        width=WIDTH * 8,
        height=HEIGHT * 8,
    )
    return CVFrame(reference, render(k), WIDTH, HEIGHT, "rgb24")


class OracleDetector:
    def __init__(self, seed=3):
        self.seed = seed
        self.calls = 0

    def detect(self, frames):
        self.calls += 1
        results = []
        for item in frames:
            k = round(item.reference.t * FPS)
            rng = random.Random(self.seed * 1000 + k)  # per frame: identical on replay

            def jitter(box, rng=rng):
                return tuple(v + rng.uniform(-0.004, 0.004) for v in box)

            detections = [RawDetection(ObjectClass.CAR, 0.9, jitter(CAR))]
            if k in PERSON_FRAMES and k != 12:  # frame 12: the detector misses everyone
                detections.append(
                    RawDetection(ObjectClass.PERSON, rng.uniform(0.7, 0.95), jitter(person_box(k)))
                )
                detections.append(
                    RawDetection(ObjectClass.BACKPACK, rng.uniform(0.6, 0.9), jitter(bag_box(k)))
                )
            if k == 40:  # a one-frame false positive never becomes a track
                detections.append(RawDetection(ObjectClass.PERSON, 0.8, (0.1, 0.1, 0.15, 0.3)))
            results.append(detections)
        return results


def engine(state=None, detector=None, recording_end=TOTAL / FPS):
    return PerceptionEngine(
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        cv_fps=FPS,
        recording_end=recording_end,
        keyframe_interval=2,
        cv_model=MODEL,
        detector=detector or OracleDetector(),
        settings=SETTINGS,
        state=state,
    )


def dump(outputs, tracks):
    return json.dumps(
        {
            "detections": [
                d.model_dump(mode="json", by_alias=True) for o in outputs for d in o.detections
            ],
            "observations": [x.model_dump(mode="json") for o in outputs for x in o.observations],
            "tracks": [t.model_dump(mode="json", by_alias=True) for t in tracks],
        },
        sort_keys=True,
    )


def full_run():
    run = engine()
    output = run.process(frame(k) for k in range(TOTAL))
    tracks = output.tracks + run.finish()
    return output, tracks


@pytest.fixture(scope="module")
def result():
    return full_run()


def by_class(tracks, object_class):
    return [t for t in tracks if t.object_class == object_class]


def test_scene_yields_one_track_per_object(result):
    _, tracks = result
    assert sorted(t.object_class.value for t in tracks) == ["backpack", "car", "person"]
    assert len({t.track_id for t in tracks}) == 3
    for track in tracks:
        Track.model_validate(track.model_dump(by_alias=True))  # P01 record


def test_person_colours_and_carried_backpack(result):
    _, tracks = result
    person = by_class(tracks, ObjectClass.PERSON)[0]
    bag = by_class(tracks, ObjectClass.BACKPACK)[0]
    attributes = person.attributes
    assert attributes.upper_colour == Colour.RED and attributes.upper_colour_confidence >= 0.8
    assert attributes.lower_colour == Colour.BLUE and attributes.lower_colour_confidence >= 0.8
    assert [c.track_id for c in attributes.carried] == [bag.track_id]
    carried = attributes.carried[0]
    assert carried.object_class == ObjectClass.BACKPACK and carried.colour == Colour.GREEN
    assert carried.confidence >= 0.9
    assert bag.attributes.colour == Colour.GREEN


def test_parked_car_colour_and_full_duration(result):
    _, tracks = result
    car = by_class(tracks, ObjectClass.CAR)[0]
    assert car.attributes.colour == Colour.WHITE
    assert car.t_start == 0 and car.t_end == pytest.approx(TOTAL / FPS)
    assert car.t_end_abs - car.t_start_abs == timedelta(seconds=TOTAL / FPS)


def test_person_track_spans_the_miss_and_ends_when_they_leave(result):
    output, tracks = result
    person = by_class(tracks, ObjectClass.PERSON)[0]
    assert person.t_start == 0 and person.t_end == pytest.approx(31 / FPS)
    observed = sorted(o.t for o in output.observations if o.track_id == person.track_id)
    assert len(observed) == len(PERSON_FRAMES) - 1  # every frame except the missed one
    # Emitted when the track expired (3 s after leaving), before the end of the recording.
    assert person in output.tracks


def test_track_frames_are_the_shared_candidate_keyframes(result):
    _, tracks = result
    car = by_class(tracks, ObjectClass.CAR)[0]
    assert car.observation_frame_ids == [UUID(int=k + 1) for k in range(0, TOTAL, 10)]


def test_false_positive_leaves_only_its_detection(result):
    output, tracks = result
    spurious = [
        d
        for d in output.detections
        if d.frame_id == UUID(int=41) and d.object_class == ObjectClass.PERSON
    ]
    assert len(spurious) == 1  # stored as a detection above the store threshold
    assert not any(o.detection_id == spurious[0].detection_id for o in output.observations)


def test_every_observation_cites_a_stored_detection(result):
    output, _ = result
    detections = {d.detection_id: d for d in output.detections}
    assert len(detections) == len(output.detections)
    for observation in output.observations:
        detection = detections[observation.detection_id]
        assert detection.frame_id == observation.frame_id and detection.bbox == observation.bbox


def test_identifiers_are_deterministic(result):
    again = full_run()
    assert dump([again[0]], again[1]) == dump([result[0]], result[1])


@pytest.mark.parametrize("cuts", [(7,), (13, 29), (1, 2, 30, 31, 45)])
def test_resuming_from_json_state_matches_an_uninterrupted_run(result, cuts):
    outputs, current = [], engine()
    bounds = [0, *cuts, TOTAL]
    for start, end in zip(bounds, bounds[1:], strict=False):
        outputs.append(current.process(frame(k) for k in range(start, end)))
        state = json.loads(json.dumps(current.to_state()))
        current = engine(state=state)
    tracks = [t for o in outputs for t in o.tracks] + current.finish()
    assert dump(outputs, tracks) == dump([result[0]], result[1])


def test_detector_must_answer_for_every_frame():
    class Broken:
        def detect(self, frames):
            return []

    with pytest.raises(PerceptionError):
        engine(detector=Broken()).process([frame(0)])


def test_checkpoint_from_other_settings_is_rejected():
    state = engine().to_state()
    with pytest.raises(PerceptionError):
        PerceptionEngine(
            video_id=VIDEO,
            camera_id=CAMERA,
            index_revision_id=REVISION,
            cv_fps=FPS,
            recording_end=TOTAL / FPS,
            keyframe_interval=2,
            cv_model=ModelSettings(model_id="other", model_version="2"),
            detector=OracleDetector(),
            settings=SETTINGS,
            state=state,
        )


@pytest.mark.parametrize("duration", [0.136, 1.936, 11.936])
def test_final_partial_sample_is_clipped_and_resumes_identically(duration):
    count = math.ceil(duration * FPS)
    whole = engine(recording_end=duration)
    output = whole.process(frame(k) for k in range(count))
    expected = [*output.tracks, *whole.finish()]
    assert expected and all(track.t_end <= duration for track in expected)
    car = next(track for track in expected if track.object_class == ObjectClass.CAR)
    assert car.t_end == duration
    assert car.t_end_abs == START + timedelta(seconds=duration)
    resumed = engine(recording_end=duration)
    split = max(0, count - 1)
    before = resumed.process(frame(k) for k in range(split))
    resumed = engine(recording_end=duration, state=json.loads(json.dumps(resumed.to_state())))
    after = resumed.process(frame(k) for k in range(split, count))
    actual = [*before.tracks, *after.tracks, *resumed.finish()]
    assert [t.model_dump() for t in actual] == [t.model_dump() for t in expected]


def test_recording_bound_changes_and_outside_frames_fail_closed():
    state = engine(recording_end=12).to_state()
    with pytest.raises(PerceptionError):
        engine(recording_end=11.936, state=state)
    with pytest.raises(PerceptionError, match="outside"):
        engine(recording_end=0.2).process([frame(1)])
    for invalid in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            engine(recording_end=invalid)
