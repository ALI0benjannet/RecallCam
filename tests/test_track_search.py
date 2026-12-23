"""R03 track search (`search_tracks`) and one track's timeline (`get_track`) over P08 tracks.

The PostgreSQL store must agree with the fixture store. The database tests run on the
migrated test database (RECALLCAM_TEST_DATABASE_URL).
"""

from datetime import timedelta

import pytest
from test_event_store_database import video_row
from test_hybrid_retrieval import CAM, EVENTS, SCOPE, T0, TRACKS, VIDEO, track

from recallcam_backend.query.retrieval import SearchScope, TrackQuery, TrackRef
from recallcam_backend.query.retrieval.memory import InMemoryTrackStore
from recallcam_backend.query.retrieval.postgres import PostgresTrackStore
from recallcam_shared.contracts.query import SubjectFilter
from recallcam_shared.database.models import Camera
from recallcam_shared.database.perception import save_perception


def person(**attributes) -> SubjectFilter:
    return SubjectFilter.model_validate({"class": "person"} | attributes)


# Track 60: a person with no observed colours, tracked 45 s from t=40, no events.
LONG = track(60, "person", 40, {}).model_copy(
    update={"t_end": 85.0, "t_end_abs": T0 + timedelta(seconds=85), "confidence": 0.5}
)
ALL_TRACKS = TRACKS + [LONG]
MEMORY = InMemoryTrackStore(ALL_TRACKS, EVENTS)

QUERIES = {
    "everything": (TrackQuery(), [57, 58, 59, 60]),
    "persons": (TrackQuery(subjects=(person(),)), [57, 59, 60]),
    "black upper": (TrackQuery(subjects=(person(upper_colour="black"),)), [57]),
    "red backpack": (
        TrackQuery(subjects=(person(carried=[{"class": "backpack", "colour": "red"}]),)),
        [57],
    ),
    "blue backpack": (
        TrackQuery(subjects=(person(carried=[{"class": "backpack", "colour": "blue"}]),)),
        [],
    ),
    "suitcase, any colour": (
        TrackQuery(subjects=(person(carried=[{"class": "suitcase"}]),)),
        [59],
    ),
    "unset colour never matches": (TrackQuery(subjects=(person(lower_colour="blue"),)), []),
    "white car or suitcase": (
        TrackQuery(
            subjects=(
                SubjectFilter.model_validate({"class": "car", "colour": "white"}),
                person(carried=[{"class": "suitcase"}]),
            )
        ),
        [58, 59],
    ),
    "over 30 s": (TrackQuery(min_duration_seconds=30), [60]),
    "confident": (TrackQuery(min_confidence=0.8), [57, 58, 59]),
}
WINDOW = SearchScope(
    camera_ids=SCOPE.camera_ids,
    revision_ids=SCOPE.revision_ids,
    t_start_abs=T0 + timedelta(seconds=15),
    t_end_abs=T0 + timedelta(seconds=35),
)


@pytest.mark.parametrize("name", list(QUERIES))
def test_fixture_store_filters(name):
    query, expected = QUERIES[name]
    assert [m.track.track_id for m in MEMORY.search(query, SCOPE, 50)] == expected
    assert MEMORY.count(query, SCOPE) == len(expected)


def test_evidence_comes_from_the_track_events():
    first = MEMORY.search(TrackQuery(subjects=(person(upper_colour="black"),)), SCOPE, 5)[0]
    assert first.ref == TrackRef(VIDEO, 57)
    assert first.event_ids == tuple(e.event_id for e in EVENTS if e.track_id == 57)
    assert first.chunk_ids and len(set(first.chunk_ids)) == len(first.chunk_ids)
    no_events = MEMORY.search(TrackQuery(min_duration_seconds=30), SCOPE, 5)[0]
    assert no_events.event_ids == () and no_events.chunk_ids == ()


def test_scope_window_limit_and_unauthorized():
    # Tracks overlapping 15-35 s: 58 (10-20) and 59 (30-40); 57 ends at 10.
    assert [m.track.track_id for m in MEMORY.search(TrackQuery(), WINDOW, 50)] == [58, 59]
    assert [m.track.track_id for m in MEMORY.search(TrackQuery(), SCOPE, 2)] == [57, 58]
    nobody = SearchScope(camera_ids=frozenset(), revision_ids=SCOPE.revision_ids)
    assert MEMORY.search(TrackQuery(), nobody, 50) == [] and MEMORY.count(TrackQuery(), nobody) == 0
    assert MEMORY.get(TrackRef(VIDEO, 57), nobody) is None


def test_get_track_timeline():
    timeline = MEMORY.get(TrackRef(VIDEO, 57), SCOPE)
    assert timeline.track.track_id == 57
    times = [e.t_abs for e in timeline.events]
    assert times == sorted(times) and {e.track_id for e in timeline.events} == {57}
    assert MEMORY.get(TrackRef(VIDEO, 999), SCOPE) is None
    assert MEMORY.get(TrackRef(CAM, 57), SCOPE) is None  # track numbers are per recording


@pytest.fixture
def store(database):
    with database() as session:
        session.add(Camera(camera_id=CAM, name="Entrance", timezone="Africa/Tunis"))
        session.flush()
        session.add(video_row(VIDEO, CAM))
        session.flush()
        save_perception(session, ALL_TRACKS, EVENTS)
        session.commit()
    return PostgresTrackStore(database)


@pytest.mark.parametrize("name", list(QUERIES))
def test_postgres_matches_fixture_store(store, name):
    query, expected = QUERIES[name]
    assert store.search(query, SCOPE, 50) == MEMORY.search(query, SCOPE, 50)
    assert store.count(query, SCOPE) == len(expected)


def test_postgres_window_limit_and_timeline(store):
    assert store.search(TrackQuery(), WINDOW, 50) == MEMORY.search(TrackQuery(), WINDOW, 50)
    assert store.search(TrackQuery(), SCOPE, 2) == MEMORY.search(TrackQuery(), SCOPE, 2)
    for ref in (TrackRef(VIDEO, 57), TrackRef(VIDEO, 60), TrackRef(VIDEO, 999)):
        assert store.get(ref, SCOPE) == MEMORY.get(ref, SCOPE)
    assert store.get(TrackRef(VIDEO, 59), WINDOW) == MEMORY.get(TrackRef(VIDEO, 59), WINDOW)
