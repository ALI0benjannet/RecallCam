"""R03 retrieval-side records: search scope, payload filters and per-retriever hits."""

from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import Contract, TimeRange, unique, validate_chunk_video
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.query import QueryPlan, Retriever


@dataclass(frozen=True)
class SearchScope:
    """What a search may return. R04 builds it from access rights; R03 enforces it.

    Every path filters by camera, published revision and time. An empty camera or
    revision set means nothing is searchable, never "everything".
    """

    camera_ids: frozenset[UUID]
    revision_ids: frozenset[UUID]
    t_start_abs: datetime | None = None
    t_end_abs: datetime | None = None

    def allows(self, payload: IndexPayload) -> bool:
        return (
            payload.camera_id in self.camera_ids
            and payload.index_revision_id in self.revision_ids
            and (self.t_end_abs is None or payload.t_start_abs < self.t_end_abs)
            and (self.t_start_abs is None or payload.t_end_abs > self.t_start_abs)
        )

    @classmethod
    def for_plan(
        cls, plan: QueryPlan, authorized_cameras: set[UUID], published_revisions: set[UUID]
    ) -> Self:
        cameras = set(authorized_cameras)
        if plan.camera_ids:
            cameras &= set(plan.camera_ids)
        window = plan.time_range
        return cls(
            camera_ids=frozenset(cameras),
            revision_ids=frozenset(published_revisions),
            t_start_abs=window.t_start_abs if window else None,
            t_end_abs=window.t_end_abs if window else None,
        )

    @property
    def empty(self) -> bool:
        return not self.camera_ids or not self.revision_ids


@dataclass(frozen=True)
class PayloadFilter:
    """Filter handed to index adapters. Adapters must apply the scope as hard filters."""

    scope: SearchScope
    kind: str = "chunk"  # "chunk" or "summary"

    def allows(self, payload: IndexPayload) -> bool:
        is_summary = payload.summary_id is not None
        return self.scope.allows(payload) and is_summary == (self.kind == "summary")


class RetrievalHit(TimeRange, Contract):
    """One retriever's ranked hit, before fusion (R05). Keeps full provenance."""

    retriever: Retriever
    rank: int = Field(ge=1)
    score: float
    video_id: UUID
    camera_id: UUID
    index_revision_id: UUID
    chunk_ids: list[str] = Field(min_length=1)
    summary_id: UUID | None = None
    event_ids: list[UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_hit(self) -> Self:
        for chunk in self.chunk_ids:
            validate_chunk_video(chunk, self.video_id)
        unique(self.chunk_ids, "chunk_ids")
        unique(self.event_ids, "event_ids")
        return self

    @classmethod
    def from_payload(
        cls, payload: IndexPayload, retriever: Retriever, rank: int, score: float, **extra
    ) -> Self:
        chunks = [payload.chunk_id] if payload.chunk_id else payload.child_chunk_ids
        return cls(
            retriever=retriever,
            rank=rank,
            score=score,
            video_id=payload.video_id,
            camera_id=payload.camera_id,
            index_revision_id=payload.index_revision_id,
            chunk_ids=chunks,
            summary_id=payload.summary_id,
            t_start=payload.t_start,
            t_end=payload.t_end,
            t_start_abs=payload.t_start_abs,
            t_end_abs=payload.t_end_abs,
            **extra,
        )
