"""P05 footage manifest and camera-day specifications (offline dataset tooling).

The manifest records which licensed source clips exist and under which terms. A
camera-day specification orders clips of one fixed viewpoint on a simulated timeline.
Neither contains footage: videos stay local and are never redistributed.
"""

import re
from datetime import datetime
from typing import Annotated, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, StringConstraints, field_validator, model_validator

from recallcam_shared.contracts.common import Contract, NonEmptyStr, unique

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
SourceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

MANIFEST_VERSION = "1.0"


class DatasetTerms(Contract):
    dataset: Slug
    name: NonEmptyStr
    url: NonEmptyStr
    licence: NonEmptyStr
    terms: NonEmptyStr
    redistribution_allowed: bool = False
    checked_on: NonEmptyStr
    approved_by: str | None = None  # team member who accepted the terms


class FootageSource(Contract):
    source_id: SourceId  # dataset clip name, e.g. UCF-Crime "Abuse043_x264"
    dataset: Slug
    path: NonEmptyStr  # relative to the local footage root
    sha256: Sha256 | None = None
    duration_seconds: float | None = Field(default=None, gt=0)
    scene: Slug | None = None
    annotations: list[NonEmptyStr] = Field(default_factory=list)  # e.g. ["uca"]

    @field_validator("path")
    @classmethod
    def portable_path(cls, value: str) -> str:
        if value.startswith("/") or "\\" in value or re.match(r"^[A-Za-z]:", value):
            raise ValueError("Use a relative POSIX path under the footage root.")
        if any(part in ("", ".", "..") for part in value.split("/")):
            raise ValueError("Footage path cannot contain empty or traversal segments.")
        return value


class FootageManifest(Contract):
    manifest_version: str = MANIFEST_VERSION
    datasets: list[DatasetTerms]
    sources: list[FootageSource] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        unique([d.dataset for d in self.datasets], "datasets")
        unique([s.source_id for s in self.sources], "sources")
        known = {d.dataset for d in self.datasets}
        for source in self.sources:
            if source.dataset not in known:
                raise ValueError(f"{source.source_id} uses undeclared dataset {source.dataset}.")
        return self

    def source(self, source_id: str) -> FootageSource:
        for item in self.sources:
            if item.source_id == source_id:
                return item
        raise KeyError(source_id)

    def terms(self, dataset: str) -> DatasetTerms:
        return next(d for d in self.datasets if d.dataset == dataset)


class ClipSpec(Contract):
    source_id: SourceId
    t_in: float = Field(default=0, ge=0)
    t_out: float | None = Field(default=None, gt=0)  # exclusive; default: clip end

    @model_validator(mode="after")
    def positive(self) -> Self:
        if self.t_out is not None and self.t_out <= self.t_in:
            raise ValueError("A clip must end after it starts.")
        return self


class OutputFormat(Contract):
    frame_rate: int = Field(default=30, ge=1, le=60)
    width: int = Field(default=320, ge=16, le=3840)
    height: int = Field(default=240, ge=16, le=2160)
    crf: int = Field(default=23, ge=0, le=51)

    @model_validator(mode="after")
    def even(self) -> Self:
        if self.width % 2 or self.height % 2:
            raise ValueError("Output width and height must be even.")
        return self


class CameraDaySpec(Contract):
    """One fixed viewpoint, clips played back to back from a local start time."""

    camera_day_id: Slug
    camera: Slug  # viewpoint key, reused by every camera-day of this viewpoint
    viewpoint: NonEmptyStr
    dataset: Slug
    timezone: NonEmptyStr
    start: datetime  # local wall-clock time, without offset
    clips: list[ClipSpec] = Field(min_length=1)
    output: OutputFormat = Field(default_factory=OutputFormat)
    notes: str | None = None

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("Use an IANA time zone such as Africa/Tunis.") from error
        return value

    @field_validator("start")
    @classmethod
    def local_time(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("Give the local start time without an offset; set timezone.")
        return value
