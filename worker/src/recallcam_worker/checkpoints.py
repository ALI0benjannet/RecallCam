"""Fenced, transactional progress for one indexing attempt."""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName, StageProgress
from recallcam_shared.database.index_cleanup import register_collections
from recallcam_shared.database.models import (
    IndexCleanupTask,
    IndexCollection,
    IndexRevision,
    JobAttempt,
    JobStage,
)
from recallcam_shared.settings import Settings
from recallcam_worker.claims import PRODUCER, Claim, owned

Publisher = Callable[[Session, JobContext, IndexValidationResult], bool]


def load_checkpoint(session: Session, row: JobStage, claim: Claim) -> Checkpoint | None:
    if row.checkpoint is None:
        if row.processed_units or row.status == "succeeded":
            raise ValueError("Missing durable batch.")
        return None
    saved = Checkpoint.model_validate(row.checkpoint)
    ctx = claim.context
    if (
        saved.job_id != ctx.job_id
        or saved.stage != row.stage
        or saved.index_revision_id != ctx.index_revision_id
        or saved.config_revision != ctx.config_revision
        or not session.scalar(
            select(JobAttempt.attempt_id).where(
                JobAttempt.job_id == ctx.job_id, JobAttempt.claim_token == saved.claim_token
            )
        )
    ):
        raise ValueError("Checkpoint belongs to another execution.")
    if row.status == "succeeded" and row.total_units not in (None, row.processed_units):
        raise ValueError("Incomplete saved stage.")
    return saved


@dataclass
class Batches:
    factory: sessionmaker
    claim: Claim
    stage: StageName
    checkpoint: Checkpoint | None
    processed_units: int = 0

    @property
    def settings(self):
        return self.claim.settings

    @property
    def camera(self):
        return self.claim.camera

    @property
    def scene_reference(self):
        return self.claim.scene_reference

    def execution_settings(self, deployment: Settings) -> Settings:
        if self.claim.runtime is None:
            raise ValueError("Missing captured runtime policy.")
        return self.claim.runtime.bind(deployment, self.claim.settings)

    def register_index_targets(self) -> None:
        with self.factory.begin() as session:
            job, _ = owned(session, self.claim)
            row = session.get(JobStage, (job.job_id, self.stage))
            if (
                job.current_stage != self.stage
                or self.stage != StageName.TEXT_EMBEDDINGS
                or row is None
                or row.status != "running"
            ):
                raise ValueError("Index destinations belong to the active text-index stage.")
            revision = session.get_one(IndexRevision, self.claim.context.index_revision_id)
            register_collections(session, revision, self.settings)

    def artifact_write(self, action: Callable[[], None]) -> None:
        with self.factory.begin() as session:
            job, _ = owned(session, self.claim)
            row = session.get(JobStage, (job.job_id, self.stage))
            if job.current_stage != self.stage or row is None or row.status != "running":
                raise ValueError("The producing stage is no longer active.")
            action()
            owned(session, self.claim)

    def index_write(self, collection: str, action: Callable[[], None]) -> None:
        # External index I/O only, never model inference. Deletion takes this same
        # video lock, so an old writer cannot recreate points after a completed purge.
        with self.factory.begin() as session:
            job, _ = owned(session, self.claim)
            row = session.get(JobStage, (job.job_id, self.stage))
            revision = session.get_one(IndexRevision, self.claim.context.index_revision_id)
            task = session.get(IndexCleanupTask, revision.index_revision_id)
            target = session.get(IndexCollection, (revision.index_revision_id, collection))
            if (
                job.current_stage != self.stage
                or row is None
                or row.status != "running"
                or revision.state != "staged"
                or target is None
                or task is None
                or task.completed_at
            ):
                raise ValueError("Index destination is not registered for this active revision.")
            action()
            owned(session, self.claim)

    def save(
        self,
        batch_index: int,
        manifest: StorageReference,
        *,
        processed: int,
        total: int | None,
        unit: str,
        persist: Callable[[Session], None] | None = None,
    ) -> None:
        ctx = self.claim.context
        checkpoint = Checkpoint(
            producer_version=PRODUCER,
            job_id=ctx.job_id,
            index_revision_id=ctx.index_revision_id,
            config_revision=ctx.config_revision,
            stage=self.stage,
            batch_index=batch_index,
            output_manifest=manifest,
            claim_token=self.claim.token,
        )
        progress = StageProgress(
            producer_version=PRODUCER,
            job_id=ctx.job_id,
            stage=self.stage,
            status="running",
            processed_units=processed,
            total_units=total,
            unit=unit,
            attempt=self.claim.attempt,
            checkpoint=checkpoint,
        )
        with self.factory.begin() as session:
            job, _ = owned(session, self.claim)
            row = session.get_one(JobStage, (ctx.job_id, self.stage))
            if row.status != "running" or job.current_stage != self.stage:
                raise ValueError("Stage is no longer active.")
            last = load_checkpoint(session, row, self.claim)
            if last and last.batch_index == batch_index:
                if (last.output_manifest, row.processed_units, row.total_units, row.unit) != (
                    manifest,
                    processed,
                    total,
                    unit,
                ):
                    raise ValueError("Conflicting replay.")
                self.checkpoint = last
                self.processed_units = row.processed_units
                return
            if (
                batch_index != (last.batch_index + 1 if last else 0)
                or processed < row.processed_units
                or (last and row.unit != unit)
                or row.total_units not in (None, total)
            ):
                raise ValueError("Inconsistent batch order or progress.")
            if persist:
                persist(session)
            row.checkpoint = checkpoint.model_dump(mode="json")
            row.processed_units, row.total_units, row.unit = (
                progress.processed_units,
                progress.total_units,
                progress.unit,
            )
            job.updated_at = func.now()
        self.checkpoint = checkpoint
        self.processed_units = processed


@dataclass
class DurableCheckpoints:
    factory: sessionmaker
    claim: Claim
    publish: Publisher | None

    def is_complete(self, context: JobContext, stage: StageName) -> bool:
        with self.factory.begin() as session:
            owned(session, self.claim)
            row = session.get_one(JobStage, (context.job_id, stage))
            if row.status != "succeeded":
                return False
            load_checkpoint(session, row, self.claim)
            if stage == StageName.FINALIZE:
                raise ValueError("Finalization and job success must commit together.")
            return True

    def started(self, context: JobContext, stage: StageName) -> Batches:
        with self.factory.begin() as session:
            job, _ = owned(session, self.claim)
            row = session.get_one(JobStage, (context.job_id, stage))
            if row.status != "pending":
                raise ValueError("Stage is not pending.")
            checkpoint = load_checkpoint(session, row, self.claim)
            job.current_stage = stage
            row.status, row.started_at = "running", func.now()
            processed = row.processed_units
        return Batches(self.factory, self.claim, stage, checkpoint, processed)

    def completed(
        self, context: JobContext, stage: StageName, result: IndexValidationResult | None
    ) -> None:
        with self.factory.begin() as session:
            job, attempt = owned(session, self.claim)
            row = session.get_one(JobStage, (context.job_id, stage))
            if (
                row.status != "running"
                or job.current_stage != stage
                or load_checkpoint(session, row, self.claim) is None
                or row.total_units not in (None, row.processed_units)
            ):
                raise ValueError("Stage outputs are incomplete.")
            if stage == StageName.FINALIZE:
                finished = set(
                    session.scalars(
                        select(JobStage.stage).where(
                            JobStage.job_id == job.job_id, JobStage.status == "succeeded"
                        )
                    )
                )
                if (
                    finished != set(StageName) - {stage}
                    or not isinstance(result, IndexValidationResult)
                    or not result.valid
                    or result.video_id != context.video_id
                    or result.index_revision_id != context.index_revision_id
                    or self.publish is None
                    or self.publish(session, context, result) is not True
                ):
                    raise ValueError("Revision validation or publication failed.")
                job.status, job.finished_at = "succeeded", func.now()
                attempt.status, attempt.finished_at = "succeeded", func.now()
            elif result is not None:
                raise ValueError("Only finalization can validate the index.")
            row.status, row.finished_at = "succeeded", func.now()

    def failed(self, context: JobContext, stage: StageName, error: Exception) -> None:
        # Raw provider errors may contain credentials, paths or personal data.
        message = f"Indexing stopped during {stage.value}. Check the worker before retrying."
        with self.factory.begin() as session:
            job, attempt = owned(session, self.claim)
            job.current_stage = stage
            row = session.get(JobStage, (context.job_id, stage))
            for item in (job, attempt, row):
                if item is not None:
                    item.status, item.finished_at, item.last_error = "failed", func.now(), message
