"""Application views for queue progress and indexing consumer presence."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from .jobs import JobStatus, StageName
from .videos import VideoRead


class JobRead(BaseModel):
    job_id: UUID
    video: VideoRead
    status: JobStatus
    current_stage: StageName | None
    processed_units: int = 0
    total_units: int | None = None
    unit: str | None = None
    position: int | None = None
    attempts: int = 0
    configuration_ready: bool = False
    configuration_pending: list[str] = Field(default_factory=list)
    configuration_profile: str | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime


ConsumerStatus = Literal[
    "offline",
    "unknown",
    "waiting_for_stages",
    "waiting_for_configuration",
    "waiting_for_dispatch",
    "running",
    "idle",
    "recovering",
    "invalid_inputs",
    "interrupted",
]


class JobPage(BaseModel):
    consumer: ConsumerStatus
    items: list[JobRead]
    total: int
    page: int
    page_size: int
