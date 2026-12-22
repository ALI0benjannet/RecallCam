"""Internal P17 measurements and administrator views, outside frozen P01 contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from recallcam_shared.contracts.common import Contract, NonEmptyStr
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig


class StageMeasurement(Contract):
    status: Literal["running", "succeeded", "failed", "skipped_completed"]
    resumed: bool | None = None
    committed_batches: int | None = Field(default=None, ge=0)
    new_committed_units: int | None = Field(default=None, ge=0)
    unit: str | None = Field(default=None, max_length=64)
    elapsed_seconds: float | None = Field(default=None, ge=0)
    worker_cpu_seconds: float | None = Field(default=None, ge=0)
    new_committed_units_per_second: float | None = Field(default=None, ge=0)
    max_sampled_worker_rss_bytes: int | None = Field(default=None, gt=0)


class MeasurementEnvironment(Contract):
    system: str = Field(max_length=80)
    machine: str = Field(max_length=80)
    python: str = Field(max_length=80)
    visible_cpu_count: int | None = Field(ge=1)


class AttemptMeasurement(Contract):
    metrics_version: Literal[1]
    report_id: UUID
    job_id: UUID
    video_id: UUID
    index_revision_id: UUID
    config_revision: NonEmptyStr
    attempt: int = Field(ge=1)
    settings: ProcessingConfig
    environment: MeasurementEnvironment
    status: Literal["running", "succeeded", "interrupted", "lost_claim"]
    queue_wait_seconds: float | None = Field(default=None, ge=0)
    elapsed_seconds: float = Field(ge=0)
    worker_cpu_seconds: float = Field(ge=0)
    stages: dict[StageName, StageMeasurement]


class StageHistory(StageMeasurement):
    name: StageName


class StageProcessingTotals(Contract):
    name: StageName
    measured_attempts: int = Field(ge=1)
    elapsed_seconds: float | None = Field(default=None, ge=0)
    worker_cpu_seconds: float | None = Field(default=None, ge=0)


class JobProcessingTotals(Contract):
    """One video's processing revision, including every retry, independent of pagination."""

    index_revision_id: UUID
    status: Literal["pending_publication", "queued", "running", "failed", "succeeded"]
    attempt_count: int = Field(ge=1)
    measured_attempt_count: int = Field(ge=0)
    measurement_state: Literal["complete", "in_progress", "partial", "unavailable"]
    measured_processing_seconds: float | None = Field(default=None, ge=0)
    measured_worker_cpu_seconds: float | None = Field(default=None, ge=0)
    max_sampled_worker_rss_bytes: int | None = Field(default=None, gt=0)
    queue_wait_seconds: float | None = Field(default=None, ge=0)
    queue_wait_measured_attempts: int = Field(ge=0)
    pending_queue_wait_seconds: float | None = Field(default=None, ge=0)
    turnaround_seconds: float | None = Field(default=None, ge=0)
    stages: list[StageProcessingTotals] = Field(default_factory=list)


class AttemptHistory(Contract):
    attempt_id: UUID
    job_id: UUID
    video_id: UUID
    video_title: str
    camera_name: str
    attempt: int
    status: Literal["running", "succeeded", "failed"]
    measurement_state: Literal["in_progress", "recorded", "incomplete", "unavailable"]
    started_at: datetime
    finished_at: datetime | None
    recorded_at: datetime | None = None
    queue_wait_seconds: float | None = Field(default=None, ge=0)
    elapsed_seconds: float | None = None
    worker_cpu_seconds: float | None = None
    max_sampled_worker_rss_bytes: int | None = None
    environment: MeasurementEnvironment | None = None
    models: dict[str, ModelSettings] = Field(default_factory=dict)
    stages: list[StageHistory] = Field(default_factory=list)
    job_totals: JobProcessingTotals | None = None


class ProcessingHistory(Contract):
    served_at: datetime
    items: list[AttemptHistory]
    total: int
    page: int
    page_size: int
