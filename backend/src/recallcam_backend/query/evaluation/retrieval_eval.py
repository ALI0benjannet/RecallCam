"""R16 retrieval evaluation: Recall@k, MRR and ablations over R05 rankings.

A case pairs a plan with its relevant evidence: chunk IDs and/or absolute time
windows (from SurvQA labels, R15). A candidate is relevant when it shares a chunk
with the labels or overlaps a labelled window; a window labelled on a camera
(`camera_windows`) also needs the candidate's camera, so a clip of another camera
at the same time does not count. Recall@k is the share of
answerable cases with at least one relevant candidate in the top k
(specification target: Recall@5 >= 70 %). Unanswerable cases are excluded from
Recall@k and reported separately: the share that returned no candidate or a
low-confidence result.

Ablations run the same cases through differently configured searches, such as a
single retriever, hybrid without reranking, and hybrid with a reranker.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_backend.query.authorization import Catalogue
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval import SearchScope
from recallcam_shared.contracts.query import QueryPlan, RankedCandidate

K_VALUES = (1, 5, 10)


@dataclass(frozen=True)
class RetrievalCase:
    case_id: str
    plan: QueryPlan | None  # None: the planner refused; the case still counts as a miss
    relevant_chunks: frozenset[str] = frozenset()
    relevant_windows: tuple[tuple[datetime, datetime], ...] = ()
    camera_windows: tuple[tuple[UUID, datetime, datetime], ...] = ()  # (camera, start, end)

    @property
    def answerable(self) -> bool:
        return bool(self.relevant_chunks or self.relevant_windows or self.camera_windows)


@dataclass
class CaseOutcome:
    case_id: str
    first_relevant_rank: int | None
    candidates: int
    low_confidence: bool


@dataclass
class RetrievalReport:
    metrics: dict[str, float]
    outcomes: list[CaseOutcome] = field(default_factory=list)


def is_relevant(candidate: RankedCandidate, case: RetrievalCase) -> bool:
    if case.relevant_chunks & set(candidate.clip.chunk_ids):
        return True
    if any(
        candidate.t_start_abs < end and candidate.t_end_abs > start
        for start, end in case.relevant_windows
    ):
        return True
    return any(
        candidate.clip.camera_id == camera
        and candidate.t_start_abs < end
        and candidate.t_end_abs > start
        for camera, start, end in case.camera_windows
    )


def evaluate_retrieval(
    ranker: Ranker,
    cases: list[RetrievalCase],
    scope_for: Callable[[QueryPlan], SearchScope],
    catalogue: Catalogue,
) -> RetrievalReport:
    if not cases:
        raise ValueError("No retrieval cases.")
    outcomes = []
    for case in cases:
        query_id = case_id_uuid(case.case_id)
        results = ranker.rank(query_id, case.plan, scope_for(case.plan), catalogue).results
        first = next(
            (c.rank for c in results.candidates if is_relevant(c, case)),
            None,
        )
        outcomes.append(
            CaseOutcome(case.case_id, first, len(results.candidates), results.low_confidence)
        )
    return RetrievalReport(summarize(cases, outcomes), outcomes)


def summarize(cases: list[RetrievalCase], outcomes: list[CaseOutcome]) -> dict[str, float]:
    answerable = [o for c, o in zip(cases, outcomes, strict=True) if c.answerable]
    unanswerable = [o for c, o in zip(cases, outcomes, strict=True) if not c.answerable]
    metrics: dict[str, float] = {
        "cases": float(len(cases)),
        "answerable": float(len(answerable)),
        "unanswerable": float(len(unanswerable)),
    }
    if answerable:
        for k in K_VALUES:
            hits = sum(
                o.first_relevant_rank is not None and o.first_relevant_rank <= k for o in answerable
            )
            metrics[f"Recall@{k}"] = 100.0 * hits / len(answerable)
        metrics["MRR"] = (
            100.0
            * sum(1 / o.first_relevant_rank for o in answerable if o.first_relevant_rank)
            / len(answerable)
        )
    if unanswerable:
        quiet = sum(o.candidates == 0 or o.low_confidence for o in unanswerable)
        metrics["unanswerable_flagged"] = 100.0 * quiet / len(unanswerable)
    return metrics


def run_ablations(
    rankers: Mapping[str, Ranker],
    cases: list[RetrievalCase],
    scope_for: Callable[[QueryPlan], SearchScope],
    catalogue: Catalogue,
) -> dict[str, dict[str, float]]:
    """Same cases through each named configuration, e.g. bm25-only, hybrid, hybrid+rerank."""
    return {
        name: evaluate_retrieval(ranker, cases, scope_for, catalogue).metrics
        for name, ranker in rankers.items()
    }


def case_id_uuid(case_id: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"r16/{case_id}")
