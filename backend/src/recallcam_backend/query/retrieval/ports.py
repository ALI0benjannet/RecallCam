"""Interfaces R03 needs from P10/P13 (encoders, vector and lexical indexes) and P09 (events).

Real adapters (Qdrant, the lexical index and PostgreSQL event queries) implement
these protocols once the producers publish them. Until then only the in-memory
fixture implementations exist.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from recallcam_backend.query.retrieval.models import PayloadFilter, SearchScope
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.query import SubjectFilter


class TextEncoder(Protocol):
    """Query-side encoder. Must share the embedding space of the indexed vectors."""

    embedding_space: str

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class VectorIndex(Protocol):
    def search(
        self, collection: str, vector: list[float], flt: PayloadFilter, limit: int
    ) -> list[tuple[IndexPayload, float]]:
        """Return payloads by descending similarity, scope filters applied."""

    def embedding_space(self, collection: str) -> str: ...


class LexicalIndex(Protocol):
    def search(
        self, text: str, flt: PayloadFilter, limit: int
    ) -> list[tuple[IndexPayload, float]]: ...


@dataclass(frozen=True)
class EventQuery:
    event_types: tuple[EventType, ...] = ()
    subjects: tuple[SubjectFilter, ...] = ()


@dataclass(frozen=True)
class EventMatch:
    """Matched events and the clip that shows them.

    The window is the chunk that holds the events when chunk boundaries are known (fixture
    store, or a chunk lookup), otherwise the events' own span with a margin. `chunk_ids` are
    the chunks cited for that window.
    """

    video_id: UUID
    camera_id: UUID
    index_revision_id: UUID
    chunk_ids: tuple[str, ...]
    window: TimeRange
    event_ids: tuple[UUID, ...]
    confidence: float

    @classmethod
    def for_chunk(
        cls, payload: IndexPayload, event_ids: tuple[UUID, ...], confidence: float
    ) -> "EventMatch":
        return cls(
            video_id=payload.video_id,
            camera_id=payload.camera_id,
            index_revision_id=payload.index_revision_id,
            chunk_ids=(payload.chunk_id,),
            window=TimeRange(
                t_start=payload.t_start,
                t_end=payload.t_end,
                t_start_abs=payload.t_start_abs,
                t_end_abs=payload.t_end_abs,
            ),
            event_ids=event_ids,
            confidence=confidence,
        )

    def allowed(self, scope: SearchScope) -> bool:
        return (
            self.camera_id in scope.camera_ids
            and self.index_revision_id in scope.revision_ids
            and (scope.t_end_abs is None or self.window.t_start_abs < scope.t_end_abs)
            and (scope.t_start_abs is None or self.window.t_end_abs > scope.t_start_abs)
        )


class EventStore(Protocol):
    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        """Chunk windows with matching events, earliest first."""

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        """Distinct matching events. Overlapping chunks never double-count."""
