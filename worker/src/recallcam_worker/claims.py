"""PostgreSQL owns the single execution lease. Redis only supplies waiting references."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.database.models import IndexingJob, JobAttempt, JobStage, OutboxEvent, Video
from recallcam_shared.processing_profiles import (
    FORMAT,
    RuntimePolicy,
    SceneContext,
    validate_configuration,
)
from recallcam_worker.indexing_outbox import INDEXING_QUEUE, WAITING, queue_member

LEASE = timedelta(seconds=60)
MAX_INTERRUPTED_ATTEMPTS = 3
CLAIM_LOCK = 724638502  # distinct from playback recovery
PRODUCER = "recallcam-worker/0.1.0"


class LostClaim(Exception):
    """The caller must discard uncommitted outputs without changing the new owner's state."""


@dataclass(frozen=True)
class Claim:
    context: JobContext
    token: UUID
    attempt: int
    settings: ProcessingConfig
    camera: CameraConfiguration
    member: str
    runtime: RuntimePolicy | None = None
    queue_wait_seconds: float | None = None
    scene_reference: SceneContext | None = None


def locked_job(session: Session, video_id: UUID, job_id: UUID):
    # Match enqueue, publication, retry and deletion lock order.
    video = session.get(Video, video_id, with_for_update=True)
    job = session.get(IndexingJob, job_id, with_for_update=True)
    return video, job


def owned(session: Session, claim: Claim) -> tuple[IndexingJob, JobAttempt]:
    ctx = claim.context
    video, job = locked_job(session, ctx.video_id, ctx.job_id)
    if (
        video is None
        or video.upload_state != "ready"
        or job is None
        or job.status != "running"
        or job.video_id != video.video_id
        or video.camera_id != ctx.camera_id
        or video.source_bucket != ctx.source.bucket
        or video.object_key != ctx.source.key
        or job.source_sha256 != video.sha256
        or job.index_revision_id != ctx.index_revision_id
        or job.config_revision != ctx.config_revision
    ):
        raise LostClaim
    attempt = session.scalar(
        select(JobAttempt)
        .where(
            JobAttempt.job_id == job.job_id,
            JobAttempt.claim_token == claim.token,
            JobAttempt.status == "running",
            JobAttempt.lease_expires_at > func.clock_timestamp(),
        )
        .with_for_update()
    )
    if attempt is None:
        raise LostClaim
    return job, attempt


def renew(factory, claim: Claim) -> None:
    with factory.begin() as session:
        _, attempt = owned(session, claim)
        now = session.scalar(select(func.clock_timestamp()))
        attempt.heartbeat_at = now
        attempt.lease_expires_at = now + LEASE


def _recover(session: Session, video_id: UUID, job_id: UUID) -> str:
    _, job = locked_job(session, video_id, job_id)
    if not job or job.status != "running":
        return "idle"
    attempt = session.scalar(
        select(JobAttempt)
        .where(JobAttempt.job_id == job_id, JobAttempt.status == "running")
        .with_for_update()
    )
    now = session.scalar(select(func.clock_timestamp()))
    if attempt and attempt.lease_expires_at and attempt.lease_expires_at > now:
        return "running"
    event = session.scalar(select(OutboxEvent).where(OutboxEvent.job_id == job_id))
    retry = event is not None and attempt is not None and attempt.attempt < MAX_INTERRUPTED_ATTEMPTS
    message = "Indexing worker lease expired."
    if attempt:
        attempt.status, attempt.finished_at, attempt.last_error = "failed", now, message
    if job.current_stage:
        row = session.get(JobStage, (job_id, job.current_stage))
        if row and row.status == "running":
            row.status = "pending" if retry else "failed"
            row.finished_at = None if retry else now
            row.last_error = None if retry else message
    if retry:
        job.status, job.current_stage = "pending_publication", None
        job.queued_at = now
        event.published_at, event.last_error = None, None
    else:
        job.status, job.finished_at, job.last_error = "failed", now, message
    return "recovering"


def claim_next(factory, client, worker_id: str, *, enabled: bool) -> Claim | str:
    """A short transaction serializes admission, never an entire model call."""
    head = client.zrange(INDEXING_QUEUE, 0, 0, withscores=True) if enabled else []
    with factory.begin() as session:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": CLAIM_LOCK}):
            return "busy"
        running = session.execute(
            select(IndexingJob.video_id, IndexingJob.job_id).where(IndexingJob.status == "running")
        ).one_or_none()
        if running:
            return _recover(session, *running)
        if not enabled:
            return "waiting_for_stages"
        first = session.execute(
            select(IndexingJob.video_id, IndexingJob.job_id)
            .where(IndexingJob.status.in_(WAITING))
            .order_by(IndexingJob.enqueue_order)
            .limit(1)
        ).first()
        if not first:
            return "idle"
        video, job = locked_job(session, *first)
        if not job or job.status != "queued" or not video or video.upload_state != "ready":
            return "waiting_for_dispatch"
        event = session.scalar(select(OutboxEvent).where(OutboxEvent.job_id == job.job_id))
        if not event or not event.published_at:
            return "waiting_for_dispatch"
        member = queue_member(event.payload)
        if not head:
            return "waiting_for_dispatch"
        key, score = head[0]
        if key not in (member, member.encode()) or score != job.enqueue_order:
            return "waiting_for_dispatch"
        snapshot = job.config_snapshot
        if snapshot.get("execution_ready") is not True or snapshot.get("format_version") != FORMAT:
            return "waiting_for_configuration"
        try:
            captured = validate_configuration(snapshot, job.config_revision)
            settings = captured.processing_config
            camera = captured.camera_configuration
            if (
                settings is None
                or camera is None
                or settings.config_revision != job.config_revision
                or camera.camera_id != video.camera_id
                or job.source_sha256 != video.sha256
                or event.payload["job_id"] != str(job.job_id)
            ):
                raise ValueError("Stale inputs")
            context = JobContext(
                producer_version=PRODUCER,
                job_id=job.job_id,
                video_id=video.video_id,
                camera_id=video.camera_id,
                index_revision_id=job.index_revision_id,
                source=StorageReference(
                    bucket=video.source_bucket,
                    key=video.object_key,
                    content_type=video.content_type,
                ),
                config_revision=job.config_revision,
                camera_config_revision=camera.configuration_id,
            )
        except ValueError:
            job.status, job.finished_at = "failed", func.now()
            job.last_error = "Invalid processing settings or source revision. Review the recording."
            return "invalid_inputs"
        number = (
            session.scalar(
                select(func.max(JobAttempt.attempt)).where(JobAttempt.job_id == job.job_id)
            )
            or 0
        ) + 1
        now = session.scalar(select(func.clock_timestamp()))
        token = uuid4()
        queue_wait = (
            (now - job.queued_at).total_seconds()
            if job.queued_at is not None and now >= job.queued_at
            else None
        )
        job.status, job.started_at, job.last_error = "running", now, None
        session.add(
            JobAttempt(
                job_id=job.job_id,
                producer_version=PRODUCER,
                worker_id=worker_id,
                claim_token=token,
                attempt=number,
                queue_wait_seconds=queue_wait,
                heartbeat_at=now,
                lease_expires_at=now + LEASE,
                started_at=now,
            )
        )
        return Claim(
            context,
            token,
            number,
            settings,
            camera,
            member,
            captured.runtime,
            queue_wait,
            captured.scene_reference,
        )
