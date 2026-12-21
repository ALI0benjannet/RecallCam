"""R03 hybrid retrieval: dense visual/caption/summary, BM25 and typed event queries.

Each retriever returns its own ranked list with provenance. Fusion, expansion,
reranking and routing belong to R05; authorization scope is built by R04 and is
enforced again here on every path.
"""

from dataclasses import dataclass, field

import httpx
from sqlalchemy.exc import SQLAlchemyError

from recallcam_backend.query.retrieval.models import PayloadFilter, RetrievalHit, SearchScope
from recallcam_backend.query.retrieval.ports import (
    EventQuery,
    EventStore,
    LexicalIndex,
    TextEncoder,
    VectorIndex,
)
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.query import Aggregation, QueryPlan, Retriever


class EmbeddingSpaceMismatch(RuntimeError):
    """The query encoder cannot be compared with the indexed vectors."""


def query_text(plan: QueryPlan) -> str | None:
    """Text for dense/BM25 search: the planner's search text, else a composed description."""
    if plan.search_text:
        return plan.search_text
    parts = []
    for subject in plan.subjects:
        words = [subject.upper_colour, subject.lower_colour, subject.colour, subject.object_class]
        description = " ".join(str(w) for w in words if w)
        for item in subject.carried:
            description += (
                f" carrying {' '.join(str(w) for w in (item.colour, item.object_class) if w)}"
            )
        parts.append(description)
    parts += plan.actions
    return "; ".join(parts) or None


def _ranked(
    results: list[tuple[IndexPayload, float]], retriever: Retriever, scope: SearchScope
) -> list[RetrievalHit]:
    allowed = [(payload, score) for payload, score in results if scope.allows(payload)]
    return [
        RetrievalHit.from_payload(payload, retriever, rank, score)
        for rank, (payload, score) in enumerate(allowed, start=1)
    ]


@dataclass
class DenseRetriever:
    retriever: Retriever
    encoder: TextEncoder
    index: VectorIndex
    collection: str
    kind: str = "chunk"

    def search(self, text: str, scope: SearchScope, limit: int) -> list[RetrievalHit]:
        indexed = self.index.embedding_space(self.collection)
        if indexed != self.encoder.embedding_space:
            raise EmbeddingSpaceMismatch(
                f"{self.collection} uses {indexed}, "
                f"query encoder uses {self.encoder.embedding_space}"
            )
        vector = self.encoder.encode([text])[0]
        results = self.index.search(self.collection, vector, PayloadFilter(scope, self.kind), limit)
        return _ranked(results, self.retriever, scope)


@dataclass
class LexicalRetriever:
    index: LexicalIndex
    kind: str = "chunk"
    retriever: Retriever = Retriever.BM25

    def search(self, text: str, scope: SearchScope, limit: int) -> list[RetrievalHit]:
        return _ranked(
            self.index.search(text, PayloadFilter(scope, self.kind), limit), self.retriever, scope
        )


@dataclass
class EventRetriever:
    store: EventStore
    retriever: Retriever = Retriever.SQL_EVENTS

    def search(self, query: EventQuery, scope: SearchScope, limit: int) -> list[RetrievalHit]:
        matches = [m for m in self.store.find(query, scope, limit) if m.allowed(scope)]
        return [
            RetrievalHit(
                retriever=self.retriever,
                rank=rank,
                score=match.confidence,
                video_id=match.video_id,
                camera_id=match.camera_id,
                index_revision_id=match.index_revision_id,
                chunk_ids=list(match.chunk_ids),
                event_ids=list(match.event_ids),
                **match.window.model_dump(),
            )
            for rank, match in enumerate(matches, start=1)
        ]

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        return self.store.count(query, scope)


@dataclass
class RetrievalResults:
    hits: dict[Retriever, list[RetrievalHit]] = field(default_factory=dict)
    count: int | None = None
    skipped: dict[Retriever, str] = field(default_factory=dict)


@dataclass
class HybridSearch:
    """Runs every applicable retriever. Missing retrievers are reported, never faked."""

    visual: DenseRetriever | None = None
    caption: DenseRetriever | None = None
    summary: DenseRetriever | None = None
    lexical: LexicalRetriever | None = None
    events: EventRetriever | None = None
    limit: int = 50

    def run(self, plan: QueryPlan, scope: SearchScope) -> RetrievalResults:
        results = RetrievalResults()
        if scope.empty:
            results.skipped = {r: "empty authorized scope" for r in Retriever}
            return results

        text = query_text(plan)
        for retriever, component in (
            (Retriever.DENSE_VISUAL, self.visual),
            (Retriever.DENSE_CAPTION, self.caption),
            (Retriever.DENSE_SUMMARY, self.summary),
            (Retriever.BM25, self.lexical),
        ):
            if component is None:
                results.skipped[retriever] = "not configured"
            elif text is None:
                results.skipped[retriever] = "no search text"
            else:
                try:
                    results.hits[retriever] = component.search(text, scope, self.limit)
                except (RuntimeError, ValueError, httpx.HTTPError):
                    # Missing/failed encoders or collections cannot masquerade as no matches.
                    results.skipped[retriever] = "retriever unavailable or incompatible"

        event_query = EventQuery(tuple(plan.event_types), tuple(plan.subjects))
        if self.events is None:
            results.skipped[Retriever.SQL_EVENTS] = "not configured"
        elif not (event_query.event_types or event_query.subjects):
            results.skipped[Retriever.SQL_EVENTS] = "no event types or subjects"
        else:
            try:
                results.hits[Retriever.SQL_EVENTS] = self.events.search(
                    event_query, scope, self.limit
                )
                if plan.aggregation == Aggregation.COUNT:
                    results.count = self.events.count(event_query, scope)
            except SQLAlchemyError:
                results.hits.pop(Retriever.SQL_EVENTS, None)
                results.skipped[Retriever.SQL_EVENTS] = "event store unavailable"
        return results
