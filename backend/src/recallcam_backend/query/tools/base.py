"""Port between the R08 tool loop and the R09 tools."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel

from recallcam_backend.query.retrieval.ports import NamedArea
from recallcam_shared.contracts.answer import Citation, EvidenceItem
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.query import RankedCandidate, RankedResults


class ToolError(RuntimeError):
    """Expected tool failure. The message is shown to the model; keep internals out of it."""


@dataclass(frozen=True)
class ToolResult:
    """Facts for the model, plus the clips it may cite."""

    content: dict[str, Any] = field(default_factory=dict)  # JSON-serializable
    evidence: tuple[EvidenceItem, ...] = ()  # best first
    count: int | None = None  # SQL-derived counts only
    # `count` uses a filter the plan cannot hold: a line, a zone, chosen tracks, an order
    refined: bool = False
    records: tuple[tuple[str, ...], ...] = ()  # tracking facts of each clip, in evidence order


@dataclass(frozen=True)
class Overview:
    """Summaries covering a long period, coarse first choice, in time order."""

    items: tuple[EvidenceItem, ...]
    gaps: tuple[tuple[datetime, datetime], ...] = ()  # parts of the period without a summary


@dataclass(frozen=True)
class Scene:
    """What is recorded for the asked cameras and period, read before any model call."""

    areas: tuple[NamedArea, ...] = ()  # lines and zones the question may name
    tracks: ToolResult | None = None  # everyone followed in a short period, if they all fit


class Tool(Protocol):
    """Build tools per query, already bound to the caller's R04 scope.

    `arguments` holds only what the model may choose; it must not be able to widen access.
    `run` receives the clips numbered so far and the seconds left for the whole query,
    which it must respect. Raise ToolError when a lookup could not be made: an empty
    result means "searched and found nothing".
    """

    name: str
    description: str
    arguments: type[BaseModel]

    def run(
        self, arguments: Any, *, evidence: Mapping[str, Citation], timeout: float
    ) -> ToolResult: ...


def evidence_key(item: EvidenceItem | RankedCandidate) -> tuple[UUID, UUID, float, float]:
    """Two records with this key show the same footage."""
    return (item.video_id, item.index_revision_id, item.t_start, item.t_end)


def evidence_from_ranked(
    results: RankedResults, captions: Mapping[UUID, str] | None = None
) -> list[EvidenceItem]:
    """R05 candidates as evidence. `captions` maps candidate ids to text."""
    captions = captions or {}
    return [
        EvidenceItem(
            **{name: getattr(c, name) for name in TimeRange.model_fields},
            video_id=c.video_id,
            index_revision_id=c.index_revision_id,
            clip=c.clip,
            score=c.score,
            found_by=[hit.retriever for hit in c.found_by],
            verified=c.verified,
            caption=captions.get(c.candidate_id) or None,
            candidate_id=c.candidate_id,
        )
        for c in results.candidates
    ]
