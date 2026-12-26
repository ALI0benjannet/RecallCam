"""R05 fusion/ranking checks on the R03 synthetic corpus. No real index, reranker or model."""

from datetime import timedelta
from uuid import UUID

import pytest
from test_hybrid_retrieval import (
    CAM,
    CHUNKS,
    EVENTS,
    REV,
    SCOPE,
    T0,
    VIDEO,
    build_search,
    plan,
)

from recallcam_backend.query.authorization import Catalogue, DropReason, RecordingState
from recallcam_backend.query.ranking import (
    Ranker,
    RankingUnavailable,
    expand_queries,
    grounding_window,
    route,
)
from recallcam_shared.contracts.query import QuestionType, RankedResults, Retriever


@pytest.fixture
def search():
    return build_search()


QUERY = UUID("77777777-7777-4777-8777-777777777771")
CATALOGUE = Catalogue(
    camera_ids=frozenset({CAM}),
    recordings={VIDEO: RecordingState(VIDEO, CAM, "ready", REV)},
)


def test_routes_by_question_type():
    assert set(route(plan(question_type="Q2", aggregation="count"))) == {Retriever.SQL_EVENTS}
    assert Retriever.DENSE_SUMMARY not in route(plan())
    summary = route(
        plan(
            question_type="Q3",
            aggregation="summary",
            time_range={
                "t_start_abs": "2026-12-17T06:00:00+01:00",
                "t_end_abs": "2026-12-17T12:00:00+01:00",
                "timezone": "Africa/Tunis",
            },
        )
    )
    assert Retriever.DENSE_SUMMARY in summary and Retriever.SQL_EVENTS not in summary
    assert QuestionType.EVENT_SEARCH not in (QuestionType.COUNTING, QuestionType.RANGE_SUMMARY)


def test_query_expansion_keeps_original_first():
    variants = expand_queries("person with a red backpack entering")
    assert variants[0] == "person with a red backpack entering"
    assert len(variants) == 3 and len(set(variants)) == 3
    assert expand_queries(None) == [None]
    assert expand_queries("a dog") == ["a dog"]


def test_moment_lookup_fuses_retrievers(search):
    report = Ranker(search).rank(QUERY, plan(), SCOPE, CATALOGUE)
    results = RankedResults.model_validate(report.results.model_dump())
    top = results.candidates[0]
    assert top.clip.chunk_ids == [CHUNKS[0].chunk_id]
    assert {hit.retriever for hit in top.found_by} >= {
        Retriever.SQL_EVENTS,
        Retriever.DENSE_CAPTION,
        Retriever.BM25,
    }
    assert top.event_ids == [EVENTS[0].event_id]
    assert results.count is None and not results.low_confidence
    assert report.skipped == {Retriever.DENSE_VISUAL: "not configured"}
    assert all(c.summary_id is None for c in results.candidates)  # summaries not routed


def test_candidate_ids_are_stable(search):
    first = Ranker(search).rank(QUERY, plan(), SCOPE, CATALOGUE).results
    second = Ranker(search).rank(QUERY, plan(), SCOPE, CATALOGUE).results
    assert [c.candidate_id for c in first.candidates] == [c.candidate_id for c in second.candidates]


def test_counting_uses_sql_only(search):
    counting = plan(
        question="How many entries?",
        question_type="Q2",
        aggregation="count",
        subjects=[],
        search_text=None,
    )
    results = Ranker(search).rank(QUERY, counting, SCOPE, CATALOGUE).results
    assert results.count == 2
    assert {h.retriever for c in results.candidates for h in c.found_by} == {Retriever.SQL_EVENTS}
    assert not results.low_confidence


def test_counting_without_event_type_also_searches_the_clips(search):
    # "How many people crossed the hall towards the counter?": a path, not a P09 event.
    counting = plan(
        question="How many people walked towards the counter?",
        question_type="Q2",
        aggregation="count",
        event_types=[],
        actions=["walks towards the counter"],
        search_text=None,
    )
    assert set(route(counting)) == set(route(plan()))  # every chunk retriever
    results = Ranker(search).rank(QUERY, counting, SCOPE, CATALOGUE).results
    assert results.count is not None  # still returned; R11 decides whether it answers
    found = {h.retriever for c in results.candidates for h in c.found_by}
    assert found - {Retriever.SQL_EVENTS}, found


def test_counting_without_event_store_is_unavailable(search):
    search.events = None
    counting = plan(question_type="Q2", aggregation="count")
    with pytest.raises(RankingUnavailable):
        Ranker(search).rank(QUERY, counting, SCOPE, CATALOGUE)


def test_deleted_recording_yields_low_confidence(search):
    deleted = Catalogue(
        camera_ids=frozenset({CAM}),
        recordings={VIDEO: RecordingState(VIDEO, CAM, "deleting", REV)},
    )
    report = Ranker(search).rank(QUERY, plan(), SCOPE, deleted)
    assert report.results.candidates == [] and report.results.low_confidence
    assert {reason for _, reason in report.dropped} == {DropReason.RECORDING_UNAVAILABLE}


def test_candidates_clipped_to_planned_range(search):
    ranged = plan(
        time_range={
            "t_start_abs": (T0 + timedelta(seconds=5)).isoformat(),
            "t_end_abs": (T0 + timedelta(seconds=25)).isoformat(),
            "timezone": "Africa/Tunis",
        }
    )
    results = Ranker(search).rank(QUERY, ranged, SCOPE, CATALOGUE).results
    first = next(c for c in results.candidates if c.clip.chunk_ids == [CHUNKS[0].chunk_id])
    assert (first.t_start, first.t_end) == (5, 10)
    assert first.clip.t_start_abs == T0 + timedelta(seconds=5)


class PreferLastChunk:
    def score(self, query, hits):
        return [1.0 if hit.chunk_ids == [CHUNKS[3].chunk_id] else 0.1 for hit in hits]


def test_reranker_reorders_head(search):
    results = Ranker(search, reranker=PreferLastChunk()).rank(QUERY, plan(), SCOPE, CATALOGUE)
    candidates = results.results.candidates
    assert candidates[0].clip.chunk_ids == [CHUNKS[3].chunk_id]
    assert [c.rank for c in candidates] == list(range(1, len(candidates) + 1))


class BrokenReranker:
    def score(self, query, hits):
        return [1.0]


def test_reranker_must_score_every_candidate(search):
    with pytest.raises(ValueError):
        Ranker(search, reranker=BrokenReranker()).rank(QUERY, plan(), SCOPE, CATALOGUE)


def test_top_k_limits_candidates(search):
    results = Ranker(search, top_k=1).rank(QUERY, plan(), SCOPE, CATALOGUE).results
    assert len(results.candidates) == 1


def test_grounding_window_padding_and_bounds(search):
    candidate = Ranker(search).rank(QUERY, plan(), SCOPE, CATALOGUE).results.candidates[0]
    window = grounding_window(candidate, padding_seconds=30, recording_end=35)
    assert (window.t_start, window.t_end) == (0, 35)
    assert window.t_start_abs == T0 and window.t_end_abs == T0 + timedelta(seconds=35)
