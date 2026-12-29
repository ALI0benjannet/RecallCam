"""R05 fusion and ranking: routed retrievers -> reciprocal rank fusion -> RankedResults.

Pipeline for one plan:
1. `route` picks the retrievers that answer this question type.
2. `expand_queries` adds a few synonym variants of the search text.
3. `HybridSearch` (R03) runs once per variant inside the R04 scope.
4. `filter_visible` (R04) drops deleted, stale or out-of-scope hits.
5. Reciprocal rank fusion merges hits of the same window, keeping every
   retriever's best rank as provenance; an optional reranker reorders the top.
6. Windows are clipped to the planned time range and emitted as R01 records.

The low-confidence threshold is a placeholder until R11 calibrates it on SurvQA.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_backend.query.authorization import Catalogue, DropReason, filter_visible
from recallcam_backend.query.planner.time_resolution import normalize
from recallcam_backend.query.retrieval import (
    EventQuery,
    HybridSearch,
    RetrievalHit,
    SearchScope,
    query_text,
)
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.query import (
    Aggregation,
    QueryPlan,
    QuestionType,
    RankedCandidate,
    RankedResults,
    Retriever,
    RetrieverHit,
)

PRODUCER_VERSION = "r05-ranking/0.5"
RRF_K = 60

CHUNK_RETRIEVERS = {
    Retriever.SQL_EVENTS: 1.0,
    Retriever.DENSE_CAPTION: 1.0,
    Retriever.DENSE_VISUAL: 1.0,
    Retriever.BM25: 0.8,
}
ROUTES: dict[QuestionType, dict[Retriever, float]] = {
    QuestionType.COUNTING: {Retriever.SQL_EVENTS: 1.0},  # count + supporting events only
    QuestionType.RANGE_SUMMARY: {Retriever.DENSE_SUMMARY: 1.0, Retriever.BM25: 0.5},
}

SYNONYMS = {
    "person": ("someone", "people"),
    "people": ("persons",),
    "car": ("vehicle",),
    "vehicle": ("car",),
    "backpack": ("bag", "rucksack"),
    "handbag": ("bag", "purse"),
    "suitcase": ("luggage",),
    "entering": ("walks in", "comes in"),
    "enters": ("walks in",),
    "enter": ("walk in",),
    "leaving": ("exiting", "walks out"),
    "leaves": ("exits",),
    "falls": ("falls down",),
}


class Reranker(Protocol):
    """Cross-encoder or VLM yes/no scorer; higher is more relevant."""

    def score(self, query: str, hits: list[RetrievalHit]) -> list[float]: ...


class RankingUnavailable(Exception):
    """The routed evidence cannot answer this plan (for example no SQL count)."""


# What P09 needs to record an event type: crossing a line, or being in a zone. STOP and
# LOITERING need neither.
NEEDS_AREA = {
    EventType.ENTRY: "line",
    EventType.EXIT: "line",
    EventType.ZONE_ENTER: "zone",
    EventType.ZONE_EXIT: "zone",
    EventType.DWELL: "zone",
}


def unrecordable(plan: QueryPlan, area_kinds: set[str]) -> bool:
    """Whether a camera with these kinds of named areas can record none of the planned types.

    "How many times did she go through the door?" planned with ENTRY, on a camera with no
    line, has a SQL count of zero that says nothing about the question.
    """
    needed = [NEEDS_AREA.get(kind) for kind in plan.event_types]
    return bool(needed) and all(kind is not None and kind not in area_kinds for kind in needed)


# "When did X ... for the first / last time?" (on normalized text: no accents, lower case).
FIRST_TIME = re.compile(
    r"\bfirst\b|\bpremiere\s+fois\b|\bpour\s+la\s+premiere\b|\ben\s+premier\b"
    r"|(?:لأول|لاول|أول|اول)\s*مرة|للمرة\s*(?:الأولى|الاولى)"
)
LAST_TIME = re.compile(
    r"\blast\b(?!\s+(?:night|week|month|year|hours?|minutes?|\d))|\bmost\s+recently\b"
    r"|\bderniere\s+fois\b|\bpour\s+la\s+derniere\b|\ben\s+dernier\b"
    r"|(?:لآخر|لاخر|آخر|اخر)\s*مرة|للمرة\s*(?:الأخيرة|الاخيرة)"
)
NEAR_BEST = 0.9  # tuned on 7 SurvQA development questions (Retrieval_Evaluation.md)


def asked_order(plan: QueryPlan) -> str | None:
    """ "first" or "last" when a Q1 question asks for the first or last time."""
    if plan.question_type != QuestionType.MOMENT_LOOKUP:
        return None
    question = normalize(plan.question)
    if plan.time_range and plan.time_range.expression:  # "last night" orders nothing
        question = question.replace(normalize(plan.time_range.expression), " ")
    if FIRST_TIME.search(question):
        return "first"
    if LAST_TIME.search(question):
        return "last"
    return None


def route(plan: QueryPlan) -> dict[Retriever, float]:
    """Retrievers and weights for a plan.

    A count with no event type ("how many people crossed the hall towards the counter?")
    asks about something SQL events do not record: its SQL count adds up every event and
    the answer rules do not use it (R11). Its evidence then comes from all chunk
    retrievers, so the agent sees the clips the question describes; the SQL count is
    still returned.
    """
    if plan.question_type == QuestionType.COUNTING and not plan.event_types:
        return CHUNK_RETRIEVERS
    return ROUTES.get(plan.question_type, CHUNK_RETRIEVERS)


def expand_queries(text: str | None, max_variants: int = 3) -> list[str | None]:
    """The original text first, then single-word synonym substitutions."""
    if text is None:
        return [None]
    variants = [text]
    for word, alternatives in SYNONYMS.items():
        pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)
        if not pattern.search(text):
            continue
        for alternative in alternatives:
            variant = pattern.sub(alternative, text, count=1)
            if variant not in variants:
                variants.append(variant)
            if len(variants) >= max_variants:
                return variants
    return variants


@dataclass
class _Fused:
    hits: list[RetrievalHit] = field(default_factory=list)
    score: float = 0.0
    best: dict[Retriever, RetrievalHit] = field(default_factory=dict)


@dataclass
class RankingReport:
    """Everything the agent and audit need besides the ranked candidates."""

    results: RankedResults
    skipped: dict[Retriever, str]
    dropped: list[tuple[RetrievalHit, DropReason]]


@dataclass
class Ranker:
    search: HybridSearch
    reranker: Reranker | None = None
    top_k: int = 20
    rerank_depth: int = 30
    low_confidence_below: float = 0.02  # uncalibrated placeholder (R11)
    # The first ranking of a question drops a count some camera cannot record; tool calls
    # (R09) keep theirs, since their line, zone or track filters choose the cameras.
    drop_blind_counts: bool = True
    max_variants: int = 3
    # Evaluation only (R16 ablations): a weight per retriever replaces the routed one, and
    # 0 leaves that retriever out. The chat never sets it.
    weight_overrides: Mapping[Retriever, float] = field(default_factory=dict)
    id_factory: Callable[[str], UUID] = field(default=lambda key: uuid5(NAMESPACE_URL, key))

    def rank(
        self, query_id: UUID, plan: QueryPlan, scope: SearchScope, catalogue: Catalogue
    ) -> RankingReport:
        weights = self._weights(route(plan))
        # A count of 0 for events some camera in scope cannot record (no line or zone, and
        # none recorded there) says nothing: there is then no count, the clips are searched
        # instead, and the agent counts with its tools (R11 never trusts a missing count).
        # A positive count stands (agreed with Ons): it is decided after the first search, so
        # every chunk retriever is searched while it may apply.
        maybe_blind = (
            self.drop_blind_counts
            and plan.question_type == QuestionType.COUNTING
            and bool(self._blind_cameras(plan, scope))
        )
        if maybe_blind:
            weights = self._weights(CHUNK_RETRIEVERS)
        by_retriever: dict[Retriever, list[list[RetrievalHit]]] = {}
        skipped: dict[Retriever, str] = {}
        count = None
        for index, variant in enumerate(expand_queries(query_text(plan), self.max_variants)):
            run = self.search.run(plan.model_copy(update={"search_text": variant}), scope)
            if index == 0:
                count = run.count
                skipped = {r: reason for r, reason in run.skipped.items() if r in weights}
            for retriever, hits in run.hits.items():
                text_free = retriever == Retriever.SQL_EVENTS
                if retriever in weights and (index == 0 or not text_free):
                    by_retriever.setdefault(retriever, []).append(hits)

        blind = maybe_blind and not count
        if maybe_blind and not blind:  # events were counted: back to the SQL-only route
            weights = self._weights(route(plan))
            by_retriever = {r: lists for r, lists in by_retriever.items() if r in weights}
            skipped = {r: reason for r, reason in skipped.items() if r in weights}
        if blind:
            count = None
        elif plan.aggregation == Aggregation.COUNT and count is None:
            raise RankingUnavailable(
                f"Counting needs the event store: {skipped.get(Retriever.SQL_EVENTS, 'no count')}."
            )

        dropped: list[tuple[RetrievalHit, DropReason]] = []
        weighted_lists = []
        for retriever, lists in by_retriever.items():
            for hits in lists:  # variants share their retriever's weight
                visibility = filter_visible(hits, scope, catalogue)
                dropped += visibility.dropped
                weighted_lists.append((weights[retriever] / len(lists), visibility.kept))

        fused = self._fuse(weighted_lists)
        inside = [f for f in fused.values() if _overlaps(f.hits[0], plan)]
        ordered = sorted(inside, key=lambda f: (-f.score, _start(f)))
        ordered = self._rerank(plan, ordered)
        ordered = in_asked_order(plan, ordered, _start)
        candidates = [
            self._candidate(item, rank, plan)
            for rank, item in enumerate(ordered[: self.top_k], start=1)
        ]
        low = not candidates or candidates[0].score < self.low_confidence_below
        results = RankedResults(
            producer_version=PRODUCER_VERSION,
            query_id=query_id,
            plan=plan,
            candidates=candidates,
            count=count if plan.aggregation == Aggregation.COUNT else None,
            low_confidence=low and plan.aggregation != Aggregation.COUNT,
        )
        return RankingReport(results=results, skipped=skipped, dropped=dropped)

    def _weights(self, routed: Mapping[Retriever, float]) -> dict[Retriever, float]:
        weights = dict(routed)
        for retriever, weight in self.weight_overrides.items():
            if weight <= 0:
                weights.pop(retriever, None)
            elif retriever in weights:
                weights[retriever] = weight
        return weights

    def _blind_cameras(self, plan: QueryPlan, scope: SearchScope) -> set[UUID]:
        """Cameras in scope that cannot record any planned event type: no line or zone for
        it in their configuration, and no such event recorded. Empty when the event store
        cannot tell, so the SQL count is kept."""
        store = getattr(self.search.events, "store", None)
        if not plan.event_types or not hasattr(store, "areas"):
            return set()
        kinds: dict[UUID, set[str]] = {}
        for area in store.areas(scope):
            kinds.setdefault(area.camera_id, set()).add(area.kind)
        blind = {c for c in scope.camera_ids if unrecordable(plan, kinds.get(c, set()))}
        if blind and hasattr(store, "count_by"):
            recorded = store.count_by(
                EventQuery(event_types=tuple(plan.event_types)), scope, "camera", "UTC"
            )
            blind = {c for c in blind if not recorded.get(str(c))}
        return blind

    @staticmethod
    def _fuse(weighted_lists: list[tuple[float, list[RetrievalHit]]]):
        fused: dict[tuple, _Fused] = {}
        for weight, hits in weighted_lists:
            for rank, hit in enumerate(hits, start=1):  # re-rank after visibility filtering
                key = (hit.video_id, hit.index_revision_id, tuple(hit.chunk_ids), hit.summary_id)
                entry = fused.setdefault(key, _Fused())
                entry.hits.append(hit)
                entry.score += weight / (RRF_K + rank)
                best = entry.best.get(hit.retriever)
                if best is None or rank < best.rank:
                    entry.best[hit.retriever] = hit.model_copy(update={"rank": rank})
        return fused

    def _rerank(self, plan: QueryPlan, ordered: list[_Fused]) -> list[_Fused]:
        text = query_text(plan)
        if self.reranker is None or text is None or not ordered:
            return ordered
        head, tail = ordered[: self.rerank_depth], ordered[self.rerank_depth :]
        scores = self.reranker.score(text, [item.hits[0] for item in head])
        if len(scores) != len(head):
            raise ValueError("Reranker must score every candidate.")
        for item, score in zip(head, scores, strict=True):
            item.score = max(float(score), 0.0)
        head.sort(key=lambda f: (-f.score, _start(f)))
        floor = head[-1].score if head else 0.0
        for item in tail:  # keep tail below the reranked head
            item.score = min(item.score, floor)
        return head + tail

    def _candidate(self, item: _Fused, rank: int, plan: QueryPlan) -> RankedCandidate:
        first = item.hits[0]
        span = _clip(first, plan)
        chunks = ",".join(first.chunk_ids)
        key = f"{first.video_id}/{first.index_revision_id}/{chunks}/{first.summary_id}"
        event_ids = list(dict.fromkeys(e for hit in item.hits for e in hit.event_ids))
        return RankedCandidate(
            producer_version=PRODUCER_VERSION,
            candidate_id=self.id_factory(key),
            rank=rank,
            score=item.score,
            video_id=first.video_id,
            index_revision_id=first.index_revision_id,
            clip=ClipReference(
                producer_version=PRODUCER_VERSION,
                camera_id=first.camera_id,
                t_start_abs=span.t_start_abs,
                t_end_abs=span.t_end_abs,
                chunk_ids=first.chunk_ids,
            ),
            found_by=[
                RetrieverHit(retriever=r, rank=hit.rank, score=hit.score)
                for r, hit in sorted(item.best.items(), key=lambda pair: pair[1].rank)
            ],
            event_ids=event_ids,
            summary_id=first.summary_id,
            **span.model_dump(),
        )


def in_asked_order(plan: QueryPlan, ordered: list, start: Callable) -> list:
    """Temporal reranking for "the first / last time": among the candidates scoring at least
    `NEAR_BEST` of the best one, the earliest (or latest) comes first.

    Similarity cannot tell the first passage of a person from the next ones: they look
    alike. The scores stay in descending order: the reordered candidates take the same
    scores, best first, so only their order changes.
    """
    order = asked_order(plan)
    if order is None or len(ordered) < 2:
        return ordered
    best = ordered[0].score
    near = [item for item in ordered if item.score >= NEAR_BEST * best]
    rest = ordered[len(near) :] if near == ordered[: len(near)] else None
    if rest is None:  # scores not sorted: leave the order alone
        return ordered
    scores = [item.score for item in near]
    near = sorted(near, key=start, reverse=order == "last")
    for item, score in zip(near, scores, strict=True):
        item.score = score
    return near + rest


def _start(item: _Fused):
    return item.hits[0].t_start_abs


def _overlaps(hit: RetrievalHit, plan: QueryPlan) -> bool:
    window = plan.time_range
    return window is None or (
        hit.t_start_abs < window.t_end_abs and hit.t_end_abs > window.t_start_abs
    )


def _clip(hit: RetrievalHit, plan: QueryPlan) -> TimeRange:
    """Clip a window to the planned range, moving relative and absolute times together."""
    start, end = hit.t_start_abs, hit.t_end_abs
    window = plan.time_range
    if window:
        start, end = max(start, window.t_start_abs), min(end, window.t_end_abs)
    head = (start - hit.t_start_abs) / timedelta(seconds=1)
    tail = (hit.t_end_abs - end) / timedelta(seconds=1)
    return TimeRange(
        t_start=hit.t_start + head,
        t_end=hit.t_end - tail,
        t_start_abs=start,
        t_end_abs=end,
    )


def grounding_window(
    candidate: RankedCandidate, padding_seconds: float = 30.0, recording_end: float | None = None
) -> TimeRange:
    """Window around a candidate for R06/R07 grounding (specification: 30–150 s)."""
    start = max(0.0, candidate.t_start - padding_seconds)
    end = candidate.t_end + padding_seconds
    if recording_end is not None:
        end = min(end, recording_end)
    return TimeRange(
        t_start=start,
        t_end=end,
        t_start_abs=candidate.t_start_abs - timedelta(seconds=candidate.t_start - start),
        t_end_abs=candidate.t_end_abs + timedelta(seconds=end - candidate.t_end),
    )
