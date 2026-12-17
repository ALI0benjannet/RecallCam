"""References to vectors and the encoder space needed to query them."""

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
from recallcam_shared.contracts.enums import EmbeddingType


class EmbeddingReference(VideoRecord, TimeRange):
    embedding_id: UUID
    embedding_type: EmbeddingType
    chunk_id: ChunkId | None = None
    caption_id: UUID | None = None
    summary_id: UUID | None = None
    child_chunk_ids: list[ChunkId] = Field(default_factory=list)
    collection: NonEmptyStr
    point_id: UUID
    model: NonEmptyStr
    model_version: NonEmptyStr
    embedding_space: NonEmptyStr
    dimensions: int = Field(gt=0)
    pooling: NonEmptyStr | None = None

    @model_validator(mode="after")
    def valid_target(self) -> Self:
        if self.embedding_type == EmbeddingType.SUMMARY:
            if self.summary_id is None or not self.child_chunk_ids:
                raise ValueError("summary vectors require a summary and child chunks")
            if self.chunk_id is not None or self.caption_id is not None:
                raise ValueError("summary vectors cannot target a caption or single chunk")
        else:
            if self.chunk_id is None:
                raise ValueError("visual and caption vectors require chunk_id")
            if self.summary_id is not None or self.child_chunk_ids:
                raise ValueError("chunk vectors cannot target summaries")
            if (self.embedding_type == EmbeddingType.CAPTION) != (self.caption_id is not None):
                raise ValueError("caption_id is required only for caption vectors")
        chunks = self.child_chunk_ids if self.chunk_id is None else [self.chunk_id]
        for chunk in chunks:
            validate_chunk_video(chunk, self.video_id)
        unique(chunks, "chunk references")
        return self
