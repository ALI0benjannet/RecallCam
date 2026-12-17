"""Hierarchical summaries of one indexed recording and its evidence."""

from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import (
    ChunkId,
    NonEmptyStr,
    TimeRange,
    VideoRecord,
    unique,
    validate_chunk_video,
)
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.selection import FrameSelection


class SummaryRequest(VideoRecord, TimeRange):
    level: SummaryLevel
    child_chunk_ids: list[ChunkId] = Field(min_length=1)
    caption_ids: list[UUID] = Field(default_factory=list)
    event_ids: list[UUID] = Field(default_factory=list)
    child_summary_ids: list[UUID] = Field(default_factory=list)
    static_selections: list[FrameSelection] = Field(default_factory=list)
    prompt_version: NonEmptyStr

    @model_validator(mode="after")
    def valid_sources(self) -> Self:
        for chunk in self.child_chunk_ids:
            validate_chunk_video(chunk, self.video_id)
        unique(self.child_chunk_ids, "child_chunk_ids")
        unique(self.caption_ids, "caption_ids")
        unique(self.event_ids, "event_ids")
        unique(self.child_summary_ids, "child_summary_ids")
        if self.static_selections:
            if self.caption_ids or self.event_ids or self.child_summary_ids:
                raise ValueError(
                    "static-only evidence cannot coexist with captions, events or child summaries"
                )
            selected_chunks = [selection.chunk_id for selection in self.static_selections]
            unique(selected_chunks, "static selection chunks")
            if set(selected_chunks) != set(self.child_chunk_ids):
                raise ValueError("static selections must cover exactly the child chunks")
            for selection in self.static_selections:
                if (selection.video_id, selection.camera_id, selection.index_revision_id) != (
                    self.video_id,
                    self.camera_id,
                    self.index_revision_id,
                ):
                    raise ValueError("static selections must share the summary source and revision")
                if (
                    selection.activity_status != "static"
                    or not selection.visual_frame_ids
                    or not selection.caption_skip_reason
                    or selection.event_ids
                    or selection.vlm_frame_ids
                    or selection.reused_caption_id is not None
                ):
                    raise ValueError(
                        "static summary evidence requires retained, explicitly skipped views"
                    )
        if not (
            self.caption_ids or self.event_ids or self.child_summary_ids or self.static_selections
        ):
            raise ValueError(
                "a summary requires captions, events, child summaries or static selections"
            )
        return self


class Summary(SummaryRequest):
    summary_id: UUID
    text: NonEmptyStr
    model: NonEmptyStr
    model_version: NonEmptyStr

    @model_validator(mode="after")
    def no_self_reference(self) -> Self:
        if self.summary_id in self.child_summary_ids:
            raise ValueError("a summary cannot reference itself")
        return self
