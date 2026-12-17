"""Execution contracts. Persistence, queue consumers and claims remain P02/P03 work."""

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from .common import BaseRecord, NonEmptyStr, StorageReference, Timestamp, VideoRecord
from .processing_config import ProcessingConfig


class StageName(StrEnum):
    PREPARE = "prepare"
    PERCEPTION = "perception"
    VISUAL_EMBEDDINGS = "visual_embeddings"
    CAPTIONS = "captions"
    SUMMARIES = "summaries"
    TEXT_EMBEDDINGS = "text_embeddings"
    FINALIZE = "finalize"


class JobStatus(StrEnum):
    PENDING_PUBLICATION = "pending_publication"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class QueueMessage(BaseRecord):
    job_id: UUID


class JobContext(VideoRecord):
    """Only persisted references. Inference endpoints and secrets stay in settings."""

    model_config = ConfigDict(frozen=True)

    job_id: UUID
    source: StorageReference
    config_revision: NonEmptyStr
    camera_config_revision: UUID

    @property
    def source_key(self) -> str:
        return self.source.key


class ProcessingJob(JobContext):
    requested_by: UUID
    status: JobStatus
    settings: ProcessingConfig
    current_stage: StageName | None = None
    created_at: Timestamp
    last_error: NonEmptyStr | None = None

    @model_validator(mode="after")
    def matching_settings(self) -> Self:
        if self.settings.config_revision != self.config_revision:
            raise ValueError("Job settings must match the captured configuration revision.")
        return self


class Checkpoint(BaseRecord):
    job_id: UUID
    index_revision_id: UUID
    config_revision: NonEmptyStr
    stage: StageName
    batch_index: int = Field(ge=0)
    output_manifest: StorageReference
    claim_token: UUID


class StageProgress(BaseRecord):
    job_id: UUID
    stage: StageName
    status: Literal["pending", "running", "succeeded", "failed"]
    processed_units: int = Field(default=0, ge=0)
    total_units: int | None = Field(default=None, ge=0)
    unit: Literal["frames", "chunks", "captions", "summaries", "records"]
    attempt: int = Field(ge=1)
    checkpoint: Checkpoint | None = None
    last_error: NonEmptyStr | None = None

    @model_validator(mode="after")
    def consistent_progress(self) -> Self:
        if self.total_units is not None and self.processed_units > self.total_units:
            raise ValueError("Progress cannot exceed its total.")
        if self.status == "succeeded" and self.total_units is not None:
            if self.processed_units != self.total_units:
                raise ValueError("Succeeded progress must reach the known total.")
        if self.checkpoint:
            if self.checkpoint.job_id != self.job_id or self.checkpoint.stage != self.stage:
                raise ValueError("Checkpoint must belong to this job and stage.")
        return self
