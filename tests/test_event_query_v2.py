"""R03 `query_events` v2: named lines and zones, tracks, duration, confidence, distinct
tracks and grouped counts. The PostgreSQL store must agree with the fixture store.

The database tests run on the migrated test database (RECALLCAM_TEST_DATABASE_URL).
"""

from datetime import timedelta
from uuid import UUID

import pytest
from test_event_store_database import video_row
from test_hybrid_retrieval import (
    BASE,
    CAM,
    CHUNKS,
    CONFIG,
    EVENTS,
    LINE,
    REV,
    SCOPE,
    T0,
    TRACKS,
    VIDEO,
    chunk_id,
)

from recallcam_backend.query.retrieval import EventQuery
from recallcam_backend.query.retrieval.memory import InMemoryEventStore
from recallcam_backend.query.retrieval.ports import StoredConfiguration, TrackRef
from recallcam_backend.query.retrieval.postgres import PostgresEventStore
from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import Event
from recallcam_shared.database.models import Camera, CameraConfiguration
from recallcam_shared.database.perception import save_perception

ZONE = UUID("99999999-9999-4999-8999-999999999993")
CONFIG_V2 = UUID("99999999-9999-4999-8999-999999999994")
LINE_V1 = {
    "line_id": str(LINE),
    "name": "Entrée portes vitrées",
    "start": {"x": 0.1, "y": 0.8},
    "end": {"x": 0.9, "y": 0.8},
    "entry_direction": "negative_to_positive",
}
WAITING = {
    "zone_id": str(ZONE),
    "name": "Waiting area",
    "polygon": [{"x": 0.1, "y": 0.1}, {"x": 0.4, "y": 0.1}, {"x": 0.4, "y": 0.4}],
}
CONFIGURATIONS = [
    StoredConfiguration(CONFIG, CAM, 1, {"lines": [LINE_V1], "zones": [WAITING]}),
    # A later version renames the line; events computed with version 1 keep its ID.
    StoredConfiguration(
        CONFIG_V2, CAM, 2, {"lines": [LINE_V1 | {"name": "Front door"}], "zones": [WAITING]}
    ),
]


def timed(number, kind, track_id, t, end, confidence, chunk, **area) -> Event:
    return Event(
        **BASE,
        video_id=VIDEO,
        camera_id=CAM,
        index_revision_id=REV,
        event_id=UUID(f"66666666-6666-4666-8666-66666666666{number}"),
        event_type=kind,
        track_id=track_id,
        t=t,
        t_abs=T0 + timedelta(seconds=t),
        t_end=end,
        t_end_abs=None if end is None else T0 + timedelta(seconds=end),
        confidence=confidence,
        chunk_ids=[chunk_id(VIDEO, chunk)],
        configuration_id=CONFIG,
        **area,
    )


MORE = [
    timed(4, "DWELL", 57, 5, 50, 0.8, 0, zone_id=ZONE),  # 45 s in the waiting area
    timed(5, "LOITERING", 59, 32, 38, 0.4, 3, zone_id=ZONE),  # 6 s, low confidence
    timed(6, "ENTRY", 57, 36, None, 0.9, 3, line_id=LINE),  # track 57 enters again
]
ALL_EVENTS = EVENTS + MORE
MEMORY = InMemoryEventStore(CHUNKS, ALL_EVENTS, TRACKS, CONFIGURATIONS)

QUERIES = {
    "line by name, any case": EventQuery(line_names=("ENTRÉE PORTES VITRÉES",)),
    "line by its newer name": EventQuery(line_names=("front door",)),
    "unknown line": EventQuery(line_names=("Back door",)),
    "zone": EventQuery(zone_names=("waiting area",)),
    "zone dwell": EventQuery(event_types=(EventType.DWELL,), zone_names=("Waiting area",)),
    "one track": EventQuery(tracks=(TrackRef(VIDEO, 57),)),
    "other recording's track 57": EventQuery(tracks=(TrackRef(CAM, 57),)),
    "over 30 s": EventQuery(min_duration_seconds=30),
    "over 5 s": EventQuery(min_duration_seconds=5),
    "confident": EventQuery(min_confidence=0.5),
    "entries": EventQuery(event_types=(EventType.ENTRY,)),
}
EXPECTED_COUNTS = {
    "line by name, any case": 4,
    "line by its newer name": 4,
    "unknown line": 0,
    "zone": 2,
    "zone dwell": 1,
    "one track": 3,
    "other recording's track 57": 0,
    "over 30 s": 1,
    "over 5 s": 2,
    "confident": 5,
    "entries": 3,
}


@pytest.mark.parametrize("name", list(QUERIES))
def test_fixture_store_filters(name):
    assert MEMORY.count(QUERIES[name], SCOPE) == EXPECTED_COUNTS[name]


def test_distinct_tracks_and_groups_in_fixture_store():
    entries = QUERIES["entries"]
    assert MEMORY.count(entries, SCOPE) == 3 and MEMORY.count_tracks(entries, SCOPE) == 2
    assert MEMORY.count_by(EventQuery(), SCOPE, "event_type", "Africa/Tunis") == {
        "DWELL": 1,
        "ENTRY": 3,
        "EXIT": 1,
        "LOITERING": 1,
    }
    assert MEMORY.count_by(EventQuery(), SCOPE, "hour", "Africa/Tunis") == {"2026-12-17 10:00": 6}
    assert MEMORY.count_by(EventQuery(), SCOPE, "camera", "UTC") == {str(CAM): 6}
    with pytest.raises(ValueError, match="Unknown grouping"):
        MEMORY.count_by(EventQuery(), SCOPE, "day", "UTC")


def test_areas_come_from_the_latest_configuration():
    areas = MEMORY.areas(SCOPE)
    assert [(a.kind, a.name) for a in areas] == [("line", "Front door"), ("zone", "Waiting area")]


@pytest.fixture
def store(database):
    with database() as session:
        session.add(Camera(camera_id=CAM, name="Entrance", timezone="Africa/Tunis"))
        session.flush()
        session.add(video_row(VIDEO, CAM))
        session.flush()
        for config in CONFIGURATIONS:
            session.add(
                CameraConfiguration(
                    configuration_id=config.configuration_id,
                    camera_id=config.camera_id,
                    version=config.version,
                    geometry=config.geometry,
                    reference_frame_id=config.configuration_id,
                    reference_width=480,
                    reference_height=270,
                )
            )
        session.flush()
        save_perception(session, TRACKS, ALL_EVENTS)
        session.commit()
    return PostgresEventStore(database)


@pytest.mark.parametrize("name", list(QUERIES))
def test_postgres_matches_fixture_store(store, name):
    query = QUERIES[name]
    assert store.count(query, SCOPE) == MEMORY.count(query, SCOPE) == EXPECTED_COUNTS[name]
    live = {e for m in store.find(query, SCOPE, 50) for e in m.event_ids}
    fixture = {e for m in MEMORY.find(query, SCOPE, 50) for e in m.event_ids}
    assert live == fixture


def test_postgres_distinct_tracks_groups_and_areas(store):
    entries = QUERIES["entries"]
    assert store.count_tracks(entries, SCOPE) == MEMORY.count_tracks(entries, SCOPE) == 2
    for by in ("camera", "event_type", "hour"):
        assert store.count_by(EventQuery(), SCOPE, by, "Africa/Tunis") == MEMORY.count_by(
            EventQuery(), SCOPE, by, "Africa/Tunis"
        )
    assert store.areas(SCOPE) == MEMORY.areas(SCOPE)
    zone = QUERIES["zone"]
    assert store.count_tracks(zone, SCOPE) == 2  # tracks 57 and 59
