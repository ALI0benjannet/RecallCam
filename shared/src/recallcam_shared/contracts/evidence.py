"""Evidence references shared by processing and future query contracts."""

from datetime import UTC
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from .common import BaseRecord, ChunkId, Timestamp, unique


class ClipReference(BaseRecord):
    camera_id: UUID
    t_start_abs: Timestamp
    t_end_abs: Timestamp
    chunk_ids: list[ChunkId] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_reference(self) -> Self:
        if self.t_end_abs.astimezone(UTC) <= self.t_start_abs.astimezone(UTC):
            raise ValueError("Clip end must follow start.")
        unique(self.chunk_ids, "chunk_ids")
        return self
