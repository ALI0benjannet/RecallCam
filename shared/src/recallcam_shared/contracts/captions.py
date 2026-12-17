"""Provider-neutral caption requests and factual, evidence-linked results."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import (
    ChunkId,
    FrameId,
    NonEmptyStr,
    TimeRange,
    VideoRecord,
    unique,
    validate_chunk_video,
)


class CaptionRequest(VideoRecord, TimeRange):
    chunk_id: ChunkId
    frame_ids: list[FrameId] = Field(min_length=1)
    track_ids: list[int] = Field(default_factory=list)
    event_ids: list[UUID] = Field(default_factory=list)
    prompt_version: NonEmptyStr

    @model_validator(mode="after")
    def valid_chunk(self) -> Self:
        validate_chunk_video(self.chunk_id, self.video_id)
        unique(self.frame_ids, "frame_ids")
        if any(track < 0 for track in self.track_ids):
            raise ValueError("track_ids must be nonnegative")
        unique(self.track_ids, "track_ids")
        unique(self.event_ids, "event_ids")
        return self


class Caption(VideoRecord, TimeRange):
    caption_id: UUID
    chunk_id: ChunkId
    text: NonEmptyStr
    source_frame_ids: list[FrameId] = Field(min_length=1)
    supporting_event_ids: list[UUID] = Field(default_factory=list)
    model: NonEmptyStr
    model_version: NonEmptyStr
    prompt_version: NonEmptyStr
    generation_method: Literal["generated", "reused"] = "generated"
    reused_from_caption_id: UUID | None = None

    @model_validator(mode="after")
    def valid_provenance(self) -> Self:
        validate_chunk_video(self.chunk_id, self.video_id)
        if (self.generation_method == "reused") != (self.reused_from_caption_id is not None):
            raise ValueError("reused captions require a source; generated captions cannot have one")
        if self.reused_from_caption_id == self.caption_id:
            raise ValueError("a caption cannot reuse itself")
        unique(self.source_frame_ids, "source_frame_ids")
        unique(self.supporting_event_ids, "supporting_event_ids")
        return self
