"""R03 PostgreSQL event store: same results as the fixture store on real P09/P08 tables.

Runs on the migrated test database (RECALLCAM_TEST_DATABASE_URL), skipped otherwise.
"""

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from test_hybrid_retrieval import (
    CAM,
    CHUNKS,
    EVENTS,
    OTHER_CAM,
    REV,
    SCOPE,
    T0,
    TRACKS,
    VIDEO,
    plan,
)

from recallcam_backend.query.authorization import Catalogue, RecordingState
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval import EventQuery, EventRetriever, HybridSearch, SearchScope
from recallcam_backend.query.retrieval.memory import InMemoryEventStore
from recallcam_backend.query.retrieval.postgres import PostgresEventStore
from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.query import Retriever, SubjectFilter
from recallcam_shared.database.models import Camera, Video
from recallcam_shared.database.perception import save_perception

OTHER_REV = UUID("44444444-4444-4444-8444-444444444444")
OTHER_VIDEO = UUID("12121212-1212-4121-8121-121212121212")


def subject(**fields) -> SubjectFilter:
    return SubjectFilter.model_validate(fields)


QUERIES = {
    "all": EventQuery(),
    "entries": EventQuery(event_types=(EventType.ENTRY,)),
    "exits": EventQuery(event_types=(EventType.EXIT,)),
    "red backpack": EventQuery(
        subjects=(
            subject(**{"class": "person", "carried": [{"class": "backpack", "colour": "red"}]}),
        )
    ),
    "black top entering": EventQuery(
        event_types=(EventType.ENTRY,),
        subjects=(subject(**{"class": "person", "upper_colour": "black"}),),
    ),
    "white car": EventQuery(subjects=(subject(**{"class": "car", "colour": "white"}),)),
    "unknown trousers": EventQuery(
        subjects=(subject(**{"class": "person", "lower_colour": "blue"}),)
    ),
    "car or suitcase": EventQuery(
        subjects=(
            subject(**{"class": "car"}),
            subject(**{"class": "person", "carried": [{"class": "suitcase"}]}),
        )
    ),
}


def video_row(video_id: UUID, camera_id: UUID) -> Video:
    return Video(
        video_id=video_id,
        camera_id=camera_id,
        title="Entrance",
        original_filename="entrance.mp4",
        content_type="video/mp4",
        expected_byte_size=100,
        byte_size=100,
        sha256="d" * 64,
        source_bucket="test",
        object_key=f"videos/{video_id}/original.mp4",
        recording_start=T0,
        recording_end=T0 + timedelta(minutes=5),
        recording_timezone="Africa/Tunis",
        upload_state="ready",
        metadata_state="ready",
        duration_seconds=300,
        width=640,
        height=480,
        frame_rate=25,
    )


def moved(record, **changes):
    data = record.model_dump(mode="json", by_alias=True) | changes
    if "event_id" in data and "index_revision_id" in changes:
        data["event_id"] = str(
            uuid5(NAMESPACE_URL, f"{changes['index_revision_id']}:{data['event_id']}")
        )
    if "chunk_ids" in data and "video_id" in changes:
        data["chunk_ids"] = [f"{changes['video_id']}-{c[-6:]}" for c in data["chunk_ids"]]
    return type(record).model_validate(data)


@pytest.fixture
def store(database):
    with database() as session:
        session.add_all(
            [
                Camera(camera_id=CAM, name="Entrance", timezone="Africa/Tunis"),
                Camera(camera_id=OTHER_CAM, name="Parking", timezone="Africa/Tunis"),
            ]
        )
        session.flush()
        session.add_all([video_row(VIDEO, CAM), video_row(OTHER_VIDEO, OTHER_CAM)])
        session.flush()
        save_perception(session, TRACKS, EVENTS)
        # The same recording under an unpublished revision, and another camera: never returned.
        save_perception(
            session,
            [moved(t, index_revision_id=str(OTHER_REV)) for t in TRACKS],
            [moved(e, index_revision_id=str(OTHER_REV)) for e in EVENTS],
        )
        save_perception(
            session,
            [moved(t, video_id=str(OTHER_VIDEO), camera_id=str(OTHER_CAM)) for t in TRACKS],
            [
                moved(
                    e,
                    video_id=str(OTHER_VIDEO),
                    camera_id=str(OTHER_CAM),
                    event_id=str(UUID(int=i)),
                )
                for i, e in enumerate(EVENTS, start=1)
            ],
        )
        session.commit()
    return PostgresEventStore(database)


MEMORY = InMemoryEventStore(CHUNKS, EVENTS, TRACKS)
CHUNK_INDEX = {(c.video_id, c.index_revision_id, c.chunk_id): c for c in CHUNKS}


def chunk_lookup(video_id, revision_id, chunk_id):
    return CHUNK_INDEX.get((video_id, revision_id, chunk_id))


def ids(matches) -> set[UUID]:
    return {event for match in matches for event in match.event_ids}


@pytest.mark.parametrize("name", list(QUERIES))
def test_same_counts_and_events_as_fixture_store(store, name):
    query = QUERIES[name]
    assert store.count(query, SCOPE) == MEMORY.count(query, SCOPE)
    assert ids(store.find(query, SCOPE, 50)) == ids(MEMORY.find(query, SCOPE, 50))


def test_overlapping_chunks_count_once(store):
    assert store.count(QUERIES["entries"], SCOPE) == 2  # event 1 is cited by two chunks


def test_scope_excludes_other_revision_camera_and_time(store):
    both = SearchScope(camera_ids=frozenset({CAM, OTHER_CAM}), revision_ids=frozenset({REV}))
    assert store.count(QUERIES["all"], both) == 6  # same events on the second camera
    late = SearchScope(
        camera_ids=SCOPE.camera_ids,
        revision_ids=SCOPE.revision_ids,
        t_start_abs=T0 + timedelta(seconds=20),
        t_end_abs=T0 + timedelta(seconds=40),
    )
    assert store.count(QUERIES["all"], late) == 1  # only the exit at 34 s
    empty = SearchScope(camera_ids=frozenset(), revision_ids=frozenset({REV}))
    assert store.count(QUERIES["all"], empty) == 0 and store.find(QUERIES["all"], empty, 5) == []


def test_without_chunk_lookup_windows_show_the_event(store):
    matches = store.find(QUERIES["entries"], SCOPE, 10)
    first = matches[0]
    assert first.event_ids == (EVENTS[0].event_id,)
    assert (first.window.t_start, first.window.t_end) == (0.0, 8.0)  # 3 s ± 5 s, clipped at 0
    assert first.window.t_start_abs == T0
    assert first.chunk_ids == tuple(EVENTS[0].chunk_ids)
    assert [m.window.t_start_abs for m in matches] == sorted(m.window.t_start_abs for m in matches)


def test_with_chunk_lookup_windows_match_fixture_store(database, store):
    looked_up = PostgresEventStore(database, chunk_lookup=chunk_lookup)
    for query in QUERIES.values():
        live = [(m.chunk_ids, m.window, m.event_ids) for m in looked_up.find(query, SCOPE, 50)]
        fixture = [(m.chunk_ids, m.window, m.event_ids) for m in MEMORY.find(query, SCOPE, 50)]
        assert live == fixture


def test_counting_question_through_ranking(store):
    search = HybridSearch(events=EventRetriever(store))
    counting = plan(
        question="How many entries?",
        question_type="Q2",
        aggregation="count",
        subjects=[],
        search_text=None,
    )
    catalogue = Catalogue(
        camera_ids=frozenset({CAM}),
        recordings={VIDEO: RecordingState(VIDEO, CAM, "ready", REV)},
    )
    results = Ranker(search).rank(UUID(int=7), counting, SCOPE, catalogue).results
    assert results.count == 2
    assert {h.retriever for c in results.candidates for h in c.found_by} == {Retriever.SQL_EVENTS}
