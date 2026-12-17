"""R03 retrieval checks on an in-memory synthetic corpus. No real index or model runs."""

from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from recallcam_backend.query.retrieval import (
    DenseRetriever,
    EmbeddingSpaceMismatch,
    EventRetriever,
    HybridSearch,
    LexicalRetriever,
    SearchScope,
    query_text,
)
from recallcam_backend.query.retrieval.matching import subject_matches
from recallcam_backend.query.retrieval.memory import (
    HashingEncoder,
    InMemoryBM25,
    InMemoryEventStore,
    InMemoryVectorIndex,
)
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import QueryPlan, Retriever, SubjectFilter

TZ = ZoneInfo("Africa/Tunis")
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAM = UUID("22222222-2222-4222-8222-222222222222")
REV = UUID("33333333-3333-4333-8333-333333333333")
OTHER_VIDEO = UUID("12121212-1212-4121-8121-121212121212")
OTHER_CAM = UUID("66666666-6666-4666-8666-666666666666")
UNPUBLISHED = UUID("77777777-7777-4777-8777-777777777777")
LINE = UUID("99999999-9999-4999-8999-999999999992")
CONFIG = UUID("99999999-9999-4999-8999-999999999991")
SUMMARY = UUID("88888888-8888-4888-8888-888888888888")
T0 = datetime(2026, 12, 17, 10, 0, tzinfo=TZ)
BASE = dict(producer_version="fixture/1.0")

CAPTIONS = [
    "A person wearing a black jacket with a red backpack walks through the entrance door.",
    "A white car parks near the gate.",
    "Two people talk near the reception desk.",
    "A person carrying a blue suitcase leaves through the entrance.",
]


def chunk_id(video: UUID, index: int) -> str:
    return f"{video}-{index:06d}"


def span(start: float, end: float) -> dict:
    return dict(
        t_start=start,
        t_end=end,
        t_start_abs=T0 + timedelta(seconds=start),
        t_end_abs=T0 + timedelta(seconds=end),
    )


def payload(index: int, video=VIDEO, camera=CAM, revision=REV, **extra) -> IndexPayload:
    return IndexPayload(
        **BASE,
        video_id=video,
        camera_id=camera,
        index_revision_id=revision,
        chunk_id=chunk_id(video, index),
        **span(index * 10, index * 10 + 10),
        **extra,
    )


CHUNKS = [payload(i) for i in range(4)]
OUT_OF_SCOPE = [
    payload(0, video=OTHER_VIDEO, camera=OTHER_CAM),  # unauthorized camera
    payload(0, video=OTHER_VIDEO, revision=UNPUBLISHED),  # unpublished revision
]
SUMMARY_PAYLOAD = IndexPayload(
    **BASE,
    video_id=VIDEO,
    camera_id=CAM,
    index_revision_id=REV,
    summary_id=SUMMARY,
    child_chunk_ids=[c.chunk_id for c in CHUNKS],
    **span(0, 40),
)


def track(track_id: int, cls: str, start: float, attributes: dict) -> Track:
    return Track.model_validate(
        BASE
        | dict(video_id=VIDEO, camera_id=CAM, index_revision_id=REV, track_id=track_id)
        | {"class": cls, "confidence": 0.9, "attributes": attributes}
        | span(start, start + 10)
    )


TRACKS = [
    track(
        57,
        "person",
        0,
        {
            "upper_colour": "black",
            "upper_colour_confidence": 0.9,
            "carried": [{"track_id": 70, "class": "backpack", "colour": "red", "confidence": 0.8}],
        },
    ),
    track(58, "car", 10, {"colour": "white", "colour_confidence": 0.9}),
    track(
        59,
        "person",
        30,
        {"carried": [{"track_id": 71, "class": "suitcase", "colour": "blue", "confidence": 0.8}]},
    ),
]


def event(number: int, kind: str, track_id: int, t: float, chunks: list[int]) -> Event:
    return Event(
        **BASE,
        video_id=VIDEO,
        camera_id=CAM,
        index_revision_id=REV,
        event_id=UUID(f"55555555-5555-4555-8555-55555555555{number}"),
        event_type=kind,
        track_id=track_id,
        t=t,
        t_abs=T0 + timedelta(seconds=t),
        confidence=0.9,
        chunk_ids=[chunk_id(VIDEO, c) for c in chunks],
        configuration_id=CONFIG,
        line_id=LINE,
    )


EVENTS = [
    event(1, "ENTRY", 57, 3, [0, 1]),  # listed in two overlapping chunks: counted once
    event(2, "ENTRY", 58, 12, [1]),
    event(3, "EXIT", 59, 34, [3]),
]


def build_search() -> HybridSearch:
    """Synthetic corpus shared with the R05 ranking tests."""
    encoder = HashingEncoder()
    vectors = InMemoryVectorIndex()
    lexical = InMemoryBM25()
    for item, text in [
        *zip(CHUNKS, CAPTIONS, strict=True),
        *((p, CAPTIONS[0]) for p in OUT_OF_SCOPE),
    ]:
        vectors.add("captions", encoder.embedding_space, item, encoder.encode([text])[0])
        lexical.add(item, text)
    vectors.add(
        "summaries",
        encoder.embedding_space,
        SUMMARY_PAYLOAD,
        encoder.encode([" ".join(CAPTIONS)])[0],
    )
    return HybridSearch(
        caption=DenseRetriever(Retriever.DENSE_CAPTION, encoder, vectors, "captions"),
        summary=DenseRetriever(
            Retriever.DENSE_SUMMARY, encoder, vectors, "summaries", kind="summary"
        ),
        lexical=LexicalRetriever(lexical),
        events=EventRetriever(InMemoryEventStore(CHUNKS, EVENTS, TRACKS)),
    )


@pytest.fixture
def search() -> HybridSearch:
    return build_search()


SCOPE = SearchScope(camera_ids=frozenset({CAM}), revision_ids=frozenset({REV}))


def plan(**changes) -> QueryPlan:
    data = dict(
        producer_version="test/0.1",
        question="When did a person with a red backpack enter?",
        language="en",
        question_type="Q1",
        subjects=[{"class": "person", "carried": [{"class": "backpack", "colour": "red"}]}],
        event_types=["ENTRY"],
        search_text="person with a red backpack entering",
    )
    return QueryPlan.model_validate(data | changes)


def test_every_path_returns_ranked_hits_with_provenance(search):
    results = search.run(plan(), SCOPE)
    assert results.skipped == {Retriever.DENSE_VISUAL: "not configured"}
    caption = results.hits[Retriever.DENSE_CAPTION]
    assert caption[0].chunk_ids == [CHUNKS[0].chunk_id]
    assert [hit.rank for hit in caption] == list(range(1, len(caption) + 1))
    assert results.hits[Retriever.BM25][0].chunk_ids == [CHUNKS[0].chunk_id]
    events = results.hits[Retriever.SQL_EVENTS]
    assert [hit.chunk_ids for hit in events] == [[CHUNKS[0].chunk_id]]
    assert events[0].event_ids == [EVENTS[0].event_id]
    for hits in results.hits.values():
        assert all(hit.retriever in results.hits for hit in hits)


def test_scope_excludes_other_cameras_and_unpublished_revisions(search):
    results = search.run(plan(), SCOPE)
    for hits in results.hits.values():
        for hit in hits:
            assert hit.camera_id == CAM and hit.index_revision_id == REV


def test_time_range_filters_every_path(search):
    window = SearchScope(
        camera_ids=SCOPE.camera_ids,
        revision_ids=SCOPE.revision_ids,
        t_start_abs=T0 + timedelta(seconds=20),
        t_end_abs=T0 + timedelta(seconds=40),
    )
    results = search.run(plan(), window)
    assert results.hits[Retriever.SQL_EVENTS] == []
    chunk_hits = results.hits[Retriever.DENSE_CAPTION] + results.hits[Retriever.BM25]
    assert {hit.chunk_ids[0] for hit in chunk_hits} <= {CHUNKS[2].chunk_id, CHUNKS[3].chunk_id}


def test_empty_scope_searches_nothing(search):
    empty = SearchScope(camera_ids=frozenset(), revision_ids=frozenset({REV}))
    results = search.run(plan(), empty)
    assert results.hits == {} and set(results.skipped) == set(Retriever)


def test_counting_deduplicates_overlapping_chunks(search):
    counting = plan(
        question="How many entries?",
        question_type="Q2",
        aggregation="count",
        subjects=[],
        search_text=None,
    )
    results = search.run(counting, SCOPE)
    assert results.count == 2  # events 1 and 2; event 1 is listed in two chunks
    assert Retriever.DENSE_CAPTION in results.skipped


def test_count_by_subject_attributes(search):
    counting = plan(
        question="How many white cars came in?",
        question_type="Q2",
        aggregation="count",
        subjects=[{"class": "car", "colour": "white"}],
        search_text=None,
    )
    assert search.run(counting, SCOPE).count == 1


def test_summary_retrieval_returns_child_chunks(search):
    hits = search.run(plan(), SCOPE).hits[Retriever.DENSE_SUMMARY]
    assert hits[0].summary_id == SUMMARY and len(hits[0].chunk_ids) == 4


def test_embedding_space_mismatch_is_refused():
    vectors = InMemoryVectorIndex()
    vectors.add("captions", "siglip@1.0", CHUNKS[0], [1.0, 0.0])
    retriever = DenseRetriever(Retriever.DENSE_CAPTION, HashingEncoder(), vectors, "captions")
    with pytest.raises(EmbeddingSpaceMismatch):
        retriever.search("person", SCOPE, 5)


def test_scope_for_plan_intersects_authorized_cameras():
    restricted = plan(camera_ids=[str(OTHER_CAM)])
    scope = SearchScope.for_plan(restricted, {CAM}, {REV})
    assert scope.empty


def test_query_text_composed_from_subjects():
    composed = plan(search_text=None, actions=["falls"])
    assert query_text(composed) == "person carrying red backpack; falls"


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ({"class": "person", "upper_colour": "black"}, True),
        ({"class": "person", "upper_colour": "red"}, False),
        ({"class": "person", "lower_colour": "blue"}, False),  # unknown colour never matches
        ({"class": "person", "carried": [{"class": "backpack"}]}, True),
        ({"class": "person", "carried": [{"class": "backpack", "colour": "blue"}]}, False),
        ({"class": "car"}, False),
    ],
)
def test_subject_matching(subject, expected):
    assert subject_matches(SubjectFilter.model_validate(subject), TRACKS[0]) is expected


def test_event_query_without_filters_is_skipped(search):
    summary = plan(
        question="Summarise the morning",
        question_type="Q3",
        aggregation="summary",
        subjects=[],
        event_types=[],
        search_text=None,
        time_range={
            "t_start_abs": "2026-12-17T06:00:00+01:00",
            "t_end_abs": "2026-12-17T12:00:00+01:00",
            "timezone": "Africa/Tunis",
        },
    )
    results = search.run(summary, SCOPE)
    assert results.skipped[Retriever.SQL_EVENTS] == "no event types or subjects"
    assert results.skipped[Retriever.DENSE_SUMMARY] == "no search text"
