"""P09 events from trajectories: crossings, zones, dwell, stops, loitering and resume."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import BoundingBox, CameraConfiguration, Event
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_worker.events import ChunkWindow, EventExtractor, EventSettings

VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
FPS = 5
DOOR = UUID("99999999-9999-4999-8999-999999999992")
LOBBY = UUID("99999999-9999-4999-8999-999999999993")

# Horizontal door line at y = 0.6, drawn left to right: below it (larger y) is positive.
CONFIGURATION = CameraConfiguration(
    producer_version="test",
    camera_id=CAMERA,
    configuration_id=UUID("99999999-9999-4999-8999-999999999991"),
    version=1,
    reference_frame_id=UUID(int=1),
    lines=[
        {
            "line_id": DOOR,
            "name": "Door",
            "start": {"x": 0.2, "y": 0.6},
            "end": {"x": 0.8, "y": 0.6},
            "entry_direction": "negative_to_positive",
        }
    ],
    zones=[
        {
            "zone_id": LOBBY,
            "name": "Lobby",
            "polygon": [
                {"x": 0.0, "y": 0.7},
                {"x": 0.5, "y": 0.7},
                {"x": 0.5, "y": 1.0},
                {"x": 0.0, "y": 1.0},
            ],
        }
    ],
)
CHUNKS = [ChunkWindow(f"{VIDEO}-{k:06d}", 8.0 * k, 8.0 * k + 10) for k in range(40)]


def extractor(state=None, settings=None, recording_end=CHUNKS[-1].t_end):
    return EventExtractor(
        camera=CONFIGURATION,
        chunks=CHUNKS,
        cv_fps=FPS,
        recording_end=recording_end,
        settings=settings,
        state=state,
    )


def observation(track, k, foot_x, foot_y, height=0.3):
    """An observation at CV frame k whose ground point is (foot_x, foot_y)."""
    width = 0.08
    return TrackObservation(
        producer_version="p08-test",
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        frame_id=UUID(int=k + 1),
        detection_id=uuid4(),
        track_id=track,
        t=k / FPS,
        t_abs=START + timedelta(seconds=k / FPS),
        bbox=BoundingBox(
            x=foot_x - width / 2, y=max(0.0, foot_y - height), width=width, height=height
        ),
    )


def run(points, object_class="person", track=0, engine=None, start=0, finish=True):
    """Feed (foot_x, foot_y) per frame; return all events including those closed at the end."""
    engine = engine or extractor()
    events = []
    for offset, (x, y) in enumerate(points):
        events += engine.observe(observation(track, start + offset, x, y), object_class, 0.9)
    if finish:
        events += engine.end(track, VIDEO, CAMERA, REVISION)
    return events


def kinds(events):
    return [e.event_type for e in events]


def test_walking_down_through_the_door_is_an_entry_and_back_up_an_exit():
    down = [(0.5, 0.3 + 0.03 * k) for k in range(20)]  # y from 0.30 to 0.87
    events = run(down)
    entries = [e for e in events if e.event_type == EventType.ENTRY]
    assert len(entries) == 1 and entries[0].line_id == DOOR
    assert entries[0].t == pytest.approx(11 / FPS)  # first frame clearly below the line
    up = [(0.4, 0.9 - 0.03 * k) for k in range(20)]
    assert EventType.EXIT in kinds(run(up))


def test_jitter_on_the_line_and_passing_beside_it_produce_no_crossing():
    jitter = [(0.5, 0.6 + (0.005 if k % 2 else -0.005)) for k in range(40)]
    assert not [e for e in run(jitter) if e.event_type in (EventType.ENTRY, EventType.EXIT)]
    beside = [(0.9, 0.3 + 0.03 * k) for k in range(20)]  # x beyond the segment's end
    assert not [e for e in run(beside) if e.event_type in (EventType.ENTRY, EventType.EXIT)]


def test_zone_enter_and_exit_are_confirmed_and_dated_at_the_change():
    path = [(0.7, 0.8)] * 5 + [(0.3, 0.8)] * 10 + [(0.7, 0.8)] * 5
    events = [e for e in run(path) if e.zone_id == LOBBY]
    assert kinds(events) == [EventType.ZONE_ENTER, EventType.ZONE_EXIT]
    assert events[0].t == pytest.approx(5 / FPS) and events[1].t == pytest.approx(15 / FPS)


def test_a_single_frame_inside_the_zone_is_ignored():
    path = [(0.7, 0.8)] * 5 + [(0.3, 0.8)] + [(0.7, 0.8)] * 5
    assert not [e for e in run(path) if e.zone_id == LOBBY]


def test_dwell_needs_the_minimum_stay():
    long_stay = [(0.7, 0.8)] * 3 + [(0.3, 0.8)] * (35 * FPS) + [(0.7, 0.8)] * 3
    dwell = [e for e in run(long_stay) if e.event_type == EventType.DWELL]
    assert len(dwell) == 1 and dwell[0].zone_id == LOBBY
    assert dwell[0].t == pytest.approx(3 / FPS)
    assert dwell[0].t_end - dwell[0].t == pytest.approx(35, abs=0.01)
    short_stay = [(0.7, 0.8)] * 3 + [(0.3, 0.8)] * (10 * FPS) + [(0.7, 0.8)] * 3
    assert EventType.DWELL not in kinds(run(short_stay))


def test_track_starting_inside_a_zone_has_no_entry_but_dwell_closes_at_its_end():
    events = run([(0.3, 0.8)] * (40 * FPS))
    assert EventType.ZONE_ENTER not in kinds(events)
    dwell = [e for e in events if e.event_type == EventType.DWELL]
    assert len(dwell) == 1 and dwell[0].t == 0 and dwell[0].t_end == pytest.approx(40)


def test_vehicle_stop_and_movement():
    stopped = [(0.6, 0.4)] * (15 * FPS) + [(0.6 + 0.02 * k, 0.4) for k in range(1, 10)]
    stops = [e for e in run(stopped, "car") if e.event_type == EventType.STOP]
    # The first frames of slow movement stay within the drift tolerance (0.15 box heights).
    assert len(stops) == 1 and stops[0].t_end - stops[0].t == pytest.approx(15, abs=0.5)
    brief = [(0.6, 0.4)] * (5 * FPS) + [(0.6 + 0.02 * k, 0.4) for k in range(1, 10)]
    assert EventType.STOP not in kinds(run(brief, "car"))
    # People never produce STOP; vehicles never produce LOITERING.
    assert EventType.STOP not in kinds(run(stopped, "person"))


def test_loitering_person():
    events = run([(0.65 + 0.01 * (k % 3), 0.4) for k in range(130 * FPS)])
    loiter = [e for e in events if e.event_type == EventType.LOITERING]
    assert len(loiter) == 1 and loiter[0].t_end == pytest.approx(130)
    walking = [(0.1 + 0.004 * k, 0.4) for k in range(200)]
    assert EventType.LOITERING not in kinds(run(walking))


def test_events_are_valid_p01_records_with_overlapping_chunks():
    down = [(0.5, 0.3 + 0.03 * k) for k in range(5)] + [(0.5, 0.75)] * 41
    # Entry at frame 5 (t = 1.0 s) belongs to chunk 0 only.
    entry = next(e for e in run(down) if e.event_type == EventType.ENTRY)
    assert entry.chunk_ids == [f"{VIDEO}-000000"]
    later = run([(0.5, 0.3 + 0.03 * k) for k in range(20)], start=40)  # entry at t = 10.2 s
    entry = next(e for e in later if e.event_type == EventType.ENTRY)
    assert entry.chunk_ids == [f"{VIDEO}-000001"]
    overlap = run([(0.5, 0.3 + 0.03 * k) for k in range(20)], start=34)  # entry at t = 9.0 s
    entry = next(e for e in overlap if e.event_type == EventType.ENTRY)
    assert entry.chunk_ids == [f"{VIDEO}-000000", f"{VIDEO}-000001"]  # counted once by ID
    for event in later:
        Event.model_validate(event.model_dump(by_alias=True))
        assert event.configuration_id == CONFIGURATION.configuration_id


def test_event_ids_are_deterministic():
    path = [(0.3, 0.3 + 0.015 * k) for k in range(40)]
    first = [e.event_id for e in run(path)]
    assert first and first == [e.event_id for e in run(path)]


def test_resume_from_json_state_matches_an_uninterrupted_run():
    path = [(0.3, 0.3 + 0.01 * k) for k in range(60)] + [(0.3, 0.9)] * (40 * FPS)
    expected = run(path)
    events, engine = [], extractor()
    for cut in range(0, len(path), 37):
        events += run(path[cut : cut + 37], engine=engine, start=cut, finish=False)
        engine = extractor(state=json.loads(json.dumps(engine.to_state())))
    events += engine.end(0, VIDEO, CAMERA, REVISION)
    assert [e.model_dump(mode="json") for e in events] == [
        e.model_dump(mode="json") for e in expected
    ]


def test_restore_rejects_other_settings_or_configuration():
    state = extractor().to_state()
    with pytest.raises(ValueError):
        extractor(state=state, settings=EventSettings(dwell_seconds=5))
    other = CONFIGURATION.model_copy(update={"configuration_id": uuid4()})
    with pytest.raises(ValueError):
        EventExtractor(
            camera=other, chunks=CHUNKS, cv_fps=FPS, recording_end=CHUNKS[-1].t_end, state=state
        )


def test_observations_must_be_in_time_order():
    engine = extractor()
    engine.observe(observation(0, 5, 0.5, 0.5), "person", 0.9)
    with pytest.raises(ValueError):
        engine.observe(observation(0, 4, 0.5, 0.5), "person", 0.9)


def test_partial_final_sample_does_not_extend_stays_or_create_a_threshold_match():
    settings = EventSettings(stop_seconds=0.5, dwell_seconds=0.5, loiter_seconds=0.5)
    current = extractor(settings=settings, recording_end=1.936)
    events = run([(0.3, 0.8)] * 10, engine=current)
    stays = [e for e in events if e.t_end is not None]
    assert stays and all(e.t_end <= 1.936 for e in stays)
    assert all(e.t_end_abs == START + timedelta(seconds=e.t_end) for e in stays)
    # Two seconds would have met the threshold using the old nominal extension.
    current = extractor(settings=EventSettings(stop_seconds=2), recording_end=1.936)
    assert EventType.STOP not in kinds(run([(0.6, 0.4)] * 10, object_class="car", engine=current))


def test_event_checkpoint_is_bound_to_recording_end_and_rate():
    current = extractor(recording_end=1.936, settings=EventSettings(dwell_seconds=0.5))
    first = run([(0.3, 0.8)] * 5, engine=current, finish=False)
    saved = json.loads(json.dumps(current.to_state()))
    resumed = extractor(recording_end=1.936, settings=EventSettings(dwell_seconds=0.5), state=saved)
    resumed_events = first + run([(0.3, 0.8)] * 5, engine=resumed, start=5)
    full = run(
        [(0.3, 0.8)] * 10,
        engine=extractor(recording_end=1.936, settings=EventSettings(dwell_seconds=0.5)),
    )
    # Observation UUIDs differ, event IDs and spans are deterministic.
    assert [e.model_dump() for e in resumed_events] == [e.model_dump() for e in full]
    with pytest.raises(ValueError, match="timeline"):
        extractor(recording_end=2, settings=EventSettings(dwell_seconds=0.5), state=saved)
    with pytest.raises(ValueError, match="outside"):
        extractor(recording_end=0.2).observe(observation(0, 1, 0.3, 0.8), "person", 0.9)
