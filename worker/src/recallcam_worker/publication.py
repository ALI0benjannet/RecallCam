"""P15 transactional foundation. Never registered until real P14 validation is available."""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import JobContext, StageName
from recallcam_shared.database.index_cleanup import schedule_cleanup
from recallcam_shared.database.models import (
    AuditEvent,
    IndexingJob,
    IndexRevision,
    JobStage,
    PublishedIndex,
    Video,
)
from recallcam_shared.database.publication import PublicationError, snapshot_matches
from recallcam_worker.claims import Claim, owned


@dataclass(frozen=True)
class ValidatedRevisionPublisher:
    """Bind to the same claim as DurableCheckpoints. The caller must not commit separately."""

    claim: Claim

    def __call__(
        self, session: Session, context: JobContext, result: IndexValidationResult
    ) -> bool:
        if context != self.claim.context:
            raise PublicationError("Publication belongs to another attempt.")
        job, _ = owned(session, self.claim)
        # Revalidate even if a caller used model_copy/model_construct without validation.
        result = IndexValidationResult.model_validate(result.model_dump(mode="json"))
        if (
            not result.valid
            or result.video_id != context.video_id
            or result.index_revision_id != context.index_revision_id
        ):
            raise PublicationError("Validation does not approve this exact revision.")
        final = session.get(JobStage, (job.job_id, StageName.FINALIZE))
        completed = set(
            session.scalars(
                select(JobStage.stage).where(
                    JobStage.job_id == job.job_id, JobStage.status == "succeeded"
                )
            )
        )
        if (
            job.current_stage != StageName.FINALIZE
            or final is None
            or final.status != "running"
            or completed != set(StageName) - {StageName.FINALIZE}
        ):
            raise PublicationError("Required stages are incomplete.")
        video = session.get_one(Video, job.video_id)
        revision = session.get(IndexRevision, job.index_revision_id, with_for_update=True)
        if (
            revision is None
            or revision.state != "staged"
            or video.metadata_state != "ready"
            or not snapshot_matches(revision, job, video)
        ):
            raise PublicationError("The staged source or configuration changed.")
        if session.scalar(
            select(IndexingJob.job_id)
            .where(
                IndexingJob.video_id == job.video_id, IndexingJob.enqueue_order > job.enqueue_order
            )
            .limit(1)
        ):
            raise PublicationError("A newer revision request exists.")
        pointer = session.get(PublishedIndex, job.video_id, with_for_update=True)
        previous = pointer.index_revision_id if pointer else None
        if previous is not None:
            old = session.get_one(IndexRevision, previous, with_for_update=True)
            if old.state != "published":
                raise PublicationError("The existing publication is inconsistent.")
            old.state, old.superseded_at = "superseded", func.now()
            schedule_cleanup(session, old)
            session.flush()  # release the per-video published-state unique slot first
        revision.validation = result.model_dump(mode="json")
        revision.state, revision.published_at = "published", func.now()
        session.flush()
        if pointer:
            pointer.index_revision_id = revision.index_revision_id
        else:
            session.add(
                PublishedIndex(video_id=job.video_id, index_revision_id=revision.index_revision_id)
            )
        session.add(
            AuditEvent(
                actor_id=job.requested_by,
                action="video.index_published",
                resource_type="video",
                resource_id=str(video.video_id),
                details={
                    "index_revision_id": str(revision.index_revision_id),
                    "previous_revision_id": str(previous) if previous else None,
                    "job_id": str(job.job_id),
                },
            )
        )
        # P03 now marks stage, job and attempt succeeded in this SAME transaction.
        return True
