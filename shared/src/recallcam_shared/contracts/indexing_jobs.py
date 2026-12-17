"""Application views for P02. Execution configuration is finalized by P03."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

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
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime


class JobPage(BaseModel):
    items: list[JobRead]
    total: int
    page: int
    page_size: int
