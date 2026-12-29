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
    CHUNK_RETRIEVERS,
    Ranker,
    RankingUnavailable,
    expand_queries,
    grounding_window,
    route,
)
from recallcam_backend.query.retrieval import SearchScope
from recallcam_shared.contracts.query import QueryTimeRange, QuestionType, RankedResults, Retriever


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


def test_counting_events_no_camera_can_record_gives_no_count_but_clips():
    # gheith-mahmoud-036: "How many times did she go through the door?" planned with ENTRY on
    # a camera without lines. Its SQL count of 0 says nothing: no count, and the clips.
    from recallcam_backend.query.retrieval import HybridSearch
    from recallcam_backend.query.retrieval.hybrid import EventRetriever
    from recallcam_backend.query.retrieval.memory import InMemoryEventStore

    search = build_search()
    no_lines = InMemoryEventStore(CHUNKS, [], [])  # no configuration, no event
    blind = HybridSearch(**{**search.__dict__, "events": EventRetriever(no_lines)})
    counting = plan(
        question="How many times did the person go through the door?",
        question_type="Q2",
        aggregation="count",
        event_types=["ENTRY"],
    )
    results = Ranker(blind).rank(QUERY, counting, SCOPE, CATALOGUE).results
    assert results.count is None  # unknown, not zero: R11 counts with its tools
    assert {h.retriever for c in results.candidates for h in c.found_by} - {Retriever.SQL_EVENTS}


def test_one_camera_without_lines_in_scope_is_enough_to_drop_the_count():
    # The diagnostic run of gheith-mahmoud-036 searched HallWide (a line) and citic-pc (none):
    # a count over both would miss citic-pc, so there is no count.
    from uuid import UUID as Id

    from recallcam_backend.query.retrieval import HybridSearch
    from recallcam_backend.query.retrieval.hybrid import EventRetriever
    from recallcam_backend.query.retrieval.memory import InMemoryEventStore
    from recallcam_backend.query.retrieval.ports import StoredConfiguration

    other = Id("99999999-9999-4999-8999-0000000000b1")
    lined = StoredConfiguration(
        Id("99999999-9999-4999-8999-0000000000b2"),
        CAM,
        1,
        {"lines": [{"line_id": str(other), "name": "Door"}], "zones": []},
    )
    store = InMemoryEventStore(CHUNKS, [], [], [lined])  # CAM has a line, `other` has none
    search = build_search()
    two = HybridSearch(**{**search.__dict__, "events": EventRetriever(store)})
    scope = SearchScope(camera_ids=frozenset({CAM, other}), revision_ids=SCOPE.revision_ids)
    counting = plan(
        question="How many entries?", question_type="Q2", aggregation="count", event_types=["ENTRY"]
    )
    assert Ranker(two)._blind_cameras(counting, scope) == {other}
    only_lined = SearchScope(camera_ids=frozenset({CAM}), revision_ids=SCOPE.revision_ids)
    assert Ranker(two)._blind_cameras(counting, only_lined) == set()


def test_a_positive_count_stands_even_with_a_camera_without_lines():
    # Ons's example: entries on CAM (with events), nothing on a camera without lines. The
    # count is right for what was recorded and stays; only a count of 0 is dropped.
    from uuid import UUID as Id

    other = Id("99999999-9999-4999-8999-0000000000b1")
    scope = SearchScope(camera_ids=frozenset({CAM, other}), revision_ids=SCOPE.revision_ids)
    counting = plan(
        question="How many entries?", question_type="Q2", aggregation="count", event_types=["ENTRY"]
    )
    ranker = Ranker(build_search())
    assert ranker._blind_cameras(counting, scope) == {other}  # it may apply…
    results = ranker.rank(QUERY, counting, scope, CATALOGUE).results
    assert results.count and results.count > 0  # …but the entries were counted
    assert {h.retriever for c in results.candidates for h in c.found_by} == {Retriever.SQL_EVENTS}


def test_recorded_events_keep_the_sql_count_even_without_known_lines(search):
    # The synthetic store has ENTRY events but no configuration rows: events prove the type
    # is recordable, so the count stands and Q2 stays on SQL events.
    counting = plan(
        question="How many entries?", question_type="Q2", aggregation="count", event_types=["ENTRY"]
    )
    results = Ranker(search).rank(QUERY, counting, SCOPE, CATALOGUE).results
    assert results.count and results.count > 0
    assert {h.retriever for c in results.candidates for h in c.found_by} == {Retriever.SQL_EVENTS}


def test_unrecordable_needs_every_planned_type_to_be_impossible():
    from recallcam_backend.query.ranking import unrecordable

    def kinds(*types):
        return plan(question_type="Q2", aggregation="count", event_types=list(types))

    assert unrecordable(kinds("ENTRY"), set())
    assert unrecordable(kinds("ENTRY", "DWELL"), set())
    assert not unrecordable(kinds("ENTRY"), {"line"})
    assert unrecordable(kinds("DWELL"), {"line"})  # dwell needs a zone
    assert not unrecordable(kinds("STOP"), set())  # stops need no area
    assert not unrecordable(kinds("ENTRY", "STOP"), set())
    assert not unrecordable(kinds(), set())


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


# --- "the first / last time": temporal reranking (R05 0.4) --------------------


@pytest.mark.parametrize(
    ("question", "order"),
    [
        ("When did the person in black first walk along the passageway?", "first"),
        ("When did she walk towards the camera for the first time?", "first"),
        ("Quand est-elle passée pour la première fois ?", "first"),
        ("متى مشى الشخص نحو الكاميرا لأول مرة؟", "first"),
        ("When did he walk towards the camera for the last time?", "last"),
        ("Quand est-il sorti pour la dernière fois ?", "last"),
        ("متى خرج الشخص من الباب لآخر مرة؟", "last"),
        ("When did a person enter last night?", None),  # a time, not an order
        ("When did a person with a red backpack enter?", None),
    ],
)
def test_asked_order_in_three_languages(question, order):
    from recallcam_backend.query.ranking import asked_order

    built = plan(question=question, question_type="Q1")
    if "last night" in question:  # the planner keeps the time words in the time range
        night = QueryTimeRange(
            t_start_abs=T0,
            t_end_abs=T0 + timedelta(hours=8),
            timezone="UTC",
            expression="last night",
        )
        built = built.model_copy(update={"time_range": night})
    assert asked_order(built) == order


def test_first_or_last_reorders_only_candidates_near_the_best():
    from types import SimpleNamespace

    from recallcam_backend.query.ranking import in_asked_order

    def item(minute, score):
        return SimpleNamespace(minute=minute, score=score)

    ranked = [item(8, 0.045), item(0, 0.043), item(4, 0.041), item(1, 0.039)]  # 0.039 < 90 %
    first = plan(question="When did she walk by for the first time?", question_type="Q1")
    result = in_asked_order(first, list(ranked), lambda i: i.minute)
    assert [i.minute for i in result] == [0, 4, 8, 1]  # minute 1 is too far below the best
    assert [i.score for i in result] == [0.045, 0.043, 0.041, 0.039]  # still descending

    ranked = [item(8, 0.045), item(0, 0.043), item(4, 0.041), item(1, 0.039)]
    last = plan(question="When did she walk by for the last time?", question_type="Q1")
    assert [i.minute for i in in_asked_order(last, ranked, lambda i: i.minute)] == [8, 4, 0, 1]

    ranked = [item(8, 0.045), item(0, 0.043)]
    other = plan(question="Show me every passage", question_type="Q4")  # not a Q1
    assert [i.minute for i in in_asked_order(other, ranked, lambda i: i.minute)] == [8, 0]


def test_ranker_puts_the_first_passage_first(search):
    # Synthetic corpus: entries at 3 s (track 57) and 12 s (track 58), both near the best.
    first = plan(question="When did a person enter for the first time?", question_type="Q1")
    results = Ranker(search).rank(QUERY, first, SCOPE, CATALOGUE).results
    starts = [c.t_start_abs for c in results.candidates]
    scores = [c.score for c in results.candidates]
    assert scores == sorted(scores, reverse=True)
    near = [c for c in results.candidates if c.score >= 0.9 * results.candidates[0].score]
    assert [c.t_start_abs for c in near] == sorted(c.t_start_abs for c in near)
    assert starts[0] == min(c.t_start_abs for c in near)


# --- R16 ablations: weight overrides (evaluation only) ------------------------


def test_weight_override_leaves_a_retriever_out_or_reweights_it(search):
    without = Ranker(search, weight_overrides={Retriever.BM25: 0.0}).rank(
        QUERY, plan(), SCOPE, CATALOGUE
    )
    found = {hit.retriever for c in without.results.candidates for hit in c.found_by}
    assert Retriever.BM25 not in found and Retriever.DENSE_CAPTION in found

    ranker = Ranker(search, weight_overrides={Retriever.BM25: 2.0, Retriever.DENSE_SUMMARY: 1.0})
    assert ranker._weights(CHUNK_RETRIEVERS)[Retriever.BM25] == 2.0
    assert Retriever.DENSE_SUMMARY not in ranker._weights(CHUNK_RETRIEVERS)  # never added
    assert Ranker(search)._weights(CHUNK_RETRIEVERS) == CHUNK_RETRIEVERS
