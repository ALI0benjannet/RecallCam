"""M1 source, frame, provisional/final chunk and dataset timeline contracts."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .common import (
    BaseRecord,
    ChunkId,
    FrameId,
    NonEmptyStr,
    StorageReference,
    TimeRange,
    Timestamp,
    VideoRecord,
    unique,
    validate_chunk_video,
)


class VideoSource(VideoRecord):
    recording_start: Timestamp
    duration_seconds: float = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    frame_rate: float = Field(gt=0)
    source: StorageReference


class Chunk(VideoRecord, TimeRange):
    chunk_id: ChunkId
    chunk_index: int = Field(ge=0)
    boundary_status: Literal["provisional", "final"]
    candidate_frame_ids: list[FrameId] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_chunk(self) -> Self:
        validate_chunk_video(self.chunk_id, self.video_id)
        if self.chunk_id != f"{self.video_id}-{self.chunk_index:06d}":
            raise ValueError("Chunk ID must contain its canonical zero-padded index.")
        unique(self.candidate_frame_ids, "candidate_frame_ids")
        return self


class FrameReference(VideoRecord):
    frame_id: FrameId
    t: float = Field(ge=0)
    t_abs: Timestamp
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    storage: StorageReference | None = None
    source_frame_index: int | None = Field(default=None, ge=0)


class CameraDayMapping(BaseRecord):
    mapping_id: UUID
    camera_id: UUID
    source_video_id: UUID
    target_video_id: UUID
    dataset: NonEmptyStr
    licence_reference: NonEmptyStr
    annotation_reference: StorageReference | None = None
    source: TimeRange
    target: TimeRange

    @model_validator(mode="after")
    def preserved_duration(self) -> Self:
        if (
            abs(
                (self.source.t_end - self.source.t_start)
                - (self.target.t_end - self.target.t_start)
            )
            > 0.001
        ):
            raise ValueError("Camera-day retiming must preserve source duration.")
        return self
