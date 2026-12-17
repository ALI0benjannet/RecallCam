"""Interfaces R03 needs from P10/P13 (encoders, vector and lexical indexes) and P09 (events).

Real adapters (Qdrant, the lexical index and PostgreSQL event queries) implement
these protocols once the producers publish them. Until then only the in-memory
fixture implementations exist.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from recallcam_backend.query.retrieval.models import PayloadFilter, SearchScope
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
    """Matched events grouped by the chunk window that holds them."""

    payload: IndexPayload
    event_ids: tuple[UUID, ...]
    confidence: float


class EventStore(Protocol):
    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        """Chunk windows with matching events, earliest first."""

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        """Distinct matching events. Overlapping chunks never double-count."""
