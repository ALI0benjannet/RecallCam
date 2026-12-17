"""Shared v1 primitives for processing handoffs."""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ChunkId = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-([0-9]{6}|[1-9][0-9]{6,})$"
    ),
]
FrameId = UUID


def require_iso_timestamp(value):
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T", value):
        raise ValueError("Use an ISO-8601 timestamp with offset.")
    return value


Timestamp = Annotated[AwareDatetime, BeforeValidator(require_iso_timestamp)]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, populate_by_name=True, serialize_by_alias=True
    )


class BaseRecord(Contract):
    schema_version: Literal["1.0"] = "1.0"
    producer_version: NonEmptyStr


class VideoRecord(BaseRecord):
    video_id: UUID
    camera_id: UUID
    index_revision_id: UUID


class TimeRange(Contract):
    t_start: float = Field(ge=0)
    t_end: float = Field(gt=0)
    t_start_abs: Timestamp
    t_end_abs: Timestamp

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        if self.t_end <= self.t_start:
            raise ValueError("Time range must have positive duration.")
        absolute = (
            self.t_end_abs.astimezone(UTC) - self.t_start_abs.astimezone(UTC)
        ).total_seconds()
        if absolute <= 0:
            raise ValueError("Absolute range must have positive duration.")
        if abs(absolute - (self.t_end - self.t_start)) > 0.001:
            raise ValueError("Absolute and relative time durations must match within 1 ms.")
        return self


class StorageReference(Contract):
    bucket: NonEmptyStr
    key: NonEmptyStr
    content_type: NonEmptyStr | None = None

    @model_validator(mode="after")
    def portable_key(self) -> Self:
        if self.key.startswith("/") or "\\" in self.key or ":" in self.key:
            raise ValueError("Use a portable object key.")
        if any(part in ("", ".", "..") for part in self.key.split("/")):
            raise ValueError("Object key cannot contain empty or traversal segments.")
        if re.search(r"[\x00-\x1f\x7f]", self.key):
            raise ValueError("Object key cannot contain control characters.")
        return self


def validate_chunk_video(chunk_id: str, video_id: UUID) -> None:
    if chunk_id.rsplit("-", 1)[0] != str(video_id):
        raise ValueError("Chunk ID must belong to the video.")


def unique(values: list, name: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{name} cannot contain duplicate identifiers.")
