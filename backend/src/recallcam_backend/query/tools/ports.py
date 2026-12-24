"""Ports implemented by PostgreSQL stores and configured runtime inference adapters."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from recallcam_backend.query.retrieval import SearchScope
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.query import GroundedMoment, RankedCandidate
from recallcam_shared.contracts.summaries import Summary


@dataclass(frozen=True)
class CaptionedChunk:
    chunk_id: str
    span: TimeRange
    text: str | None  # None for a chunk that was not captioned


class CaptionStore(Protocol):
    """P11 captions by chunk."""

    def captions(self, revision_id: UUID, chunk_ids: Sequence[str]) -> Mapping[str, str]:
        """Caption text per chunk id. Omit chunks without a caption."""

    def during(self, revision_id: UUID, span: TimeRange) -> list[CaptionedChunk]:
        """Final chunks of a recording that overlap `span`, in time order, captioned or not."""


class SummaryStore(Protocol):
    """P12 summaries."""

    def find(self, level: SummaryLevel, scope: SearchScope) -> list[Summary]:
        """Summaries of this level that overlap the scope."""

    def get(self, revision_id: UUID, summary_id: UUID) -> Summary | None: ...


class Grounder(Protocol):
    """R06 baseline or R07 trained model."""

    def ground(
        self, query: str, candidate: RankedCandidate, window: TimeRange
    ) -> list[GroundedMoment]: ...


@dataclass(frozen=True)
class Observation:
    text: str  # what is visible, in plain words
    supports_question: bool | None  # about the user's question; None when it cannot be told


class ClipInspector(Protocol):
    """R10 query-time VLM check."""

    def inspect(
        self, clip: EvidenceItem, *, user_question: str, focus: str, timeout: float
    ) -> Observation:
        """`focus` is the model's detailed question. Judge support for `user_question` only."""
