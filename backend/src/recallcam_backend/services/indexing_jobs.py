"""Durable explicit indexing requests. Publication runs in the worker."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session, aliased

from recallcam_backend.security import Principal
from recallcam_backend.services.audit import record_audit
from recallcam_backend.services.camera_configurations import latest_configuration, to_record
from recallcam_backend.services.videos import read_video, visible_video
from recallcam_shared.contracts.indexing_jobs import JobRead
from recallcam_shared.contracts.jobs import QueueMessage, StageName
from recallcam_shared.contracts.perception import CameraConfiguration as CameraConfigurationRecord
from recallcam_shared.database.models import (
    Artifact,
    Camera,
    CameraSceneReference,
    IndexingJob,
    IndexRevision,
    JobAttempt,
    JobStage,
    OutboxEvent,
    Video,
)
from recallcam_shared.database.publication import snapshot_matches, stage_revision
from recallcam_shared.processing_profiles import (
    ProcessingProfileError,
    SceneContext,
    capture_configuration,
    configuration_summary,
    load_profile,
    validate_configuration,
)
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage

ACTIVE = ("pending_publication", "queued", "running")


def configuration_snapshot(
    settings: Settings,
    camera_configuration: CameraConfigurationRecord | None = None,
    scene_reference: SceneContext | None = None,
) -> tuple[str, dict]:
    """Capture versioned inputs, without endpoint addresses or credentials."""
    try:
        return capture_configuration(
            settings,
            camera_configuration,
            load_profile(settings.processing_config_path),
            scene_reference,
        )
    except ProcessingProfileError:
        raise HTTPException(
            status_code=503, detail="The configured processing profile is unreadable or invalid."
        ) from None


def resolve_configuration(
    session: Session, job_id: UUID, current: Principal, settings: Settings
) -> IndexingJob:
    original = session.get(IndexingJob, job_id)
    if original is None:
        raise HTTPException(status_code=404, detail="Processing job not found.")
    video = visible_video(session, original.video_id, current, lock=True)
    job = session.scalar(
        select(IndexingJob)
        .where(IndexingJob.job_id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found.")
    stages = list(session.scalars(select(JobStage).where(JobStage.job_id == job_id)))
    attempted = session.scalar(
        select(JobAttempt.attempt_id).where(JobAttempt.job_id == job_id).limit(1)
    )
    if (
        job.status not in ("pending_publication", "queued")
        or attempted
        or job.started_at
        or job.current_stage
        or any(
            stage.status != "pending"
            or stage.checkpoint is not None
            or stage.processed_units
            or stage.total_units is not None
            or stage.started_at
            or stage.finished_at
            or stage.output_references is not None
            or stage.metrics is not None
            for stage in stages
        )
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Only unstarted waiting jobs can resolve their configuration. "
                "Reprocess with a new job to change attempted inputs."
            ),
        )
    revision = session.get(IndexRevision, job.index_revision_id, with_for_update=True)
    if (
        revision is None
        or revision.state != "staged"
        or revision.validation is not None
        or revision.published_at
        or not snapshot_matches(revision, job, video)
    ):
        raise HTTPException(
            status_code=409, detail="The index revision can no longer change its configuration."
        )
    validate_source(video, settings)
    if job.source_sha256 != video.sha256:
        raise HTTPException(
            status_code=409, detail="The original has changed. Create a new processing job."
        )
    try:
        existing = validate_configuration(job.config_snapshot, job.config_revision)
        if existing.execution_ready:
            return job
        camera = existing.camera_configuration
        scene_reference = existing.scene_reference
    except (ValueError, TypeError):
        scene_reference = None
        # Legacy snapshots still preserve their exact P07 configuration when valid.
        try:
            camera = CameraConfigurationRecord.model_validate(
                job.config_snapshot.get("camera_configuration")
            )
        except ValueError:
            camera = None
    if camera is None:
        latest = latest_configuration(session, video.camera_id)
        camera = to_record(latest) if latest else None
    if camera is not None and camera.camera_id != video.camera_id:
        raise HTTPException(
            status_code=409, detail="The captured camera configuration belongs to another camera."
        )
    config_revision, snapshot = configuration_snapshot(settings, camera, scene_reference)
    job.config_revision, job.config_snapshot = config_revision, snapshot
    revision.config_revision = config_revision
    record_audit(
        session,
        actor_id=current.user_id,
        action="video.processing_configuration_resolved",
        resource_type="video",
        resource_id=video.video_id,
        details={"job_id": str(job_id), "configuration_ready": snapshot["execution_ready"]},
    )
    session.commit()
    session.refresh(job)
    return job


def active_job(session: Session, video_id: UUID) -> IndexingJob | None:
    return session.scalar(
        select(IndexingJob).where(IndexingJob.video_id == video_id, IndexingJob.status.in_(ACTIVE))
    )


def validate_source(video: Video, settings: Settings) -> None:
    if (
        video.upload_state != "ready"
        or video.metadata_state != "ready"
        or not video.object_key
        or not video.sha256
        or not video.byte_size
        or not video.duration_seconds
        or not video.width
        or not video.height
        or not video.frame_rate
        or not video.recording_end
    ):
        raise HTTPException(
            status_code=409,
            detail="The original recording and its metadata must finish uploading first.",
        )
    S3Storage(settings).check_original(video.source_bucket, video.object_key, video.byte_size)


def request_processing(
    session: Session, video_id: UUID, current: Principal, settings: Settings
) -> IndexingJob:
    video = visible_video(session, video_id, current, lock=True)
    existing = active_job(session, video_id)
    if existing is not None:
        return existing
    validate_source(video, settings)
    camera_configuration = latest_configuration(session, video.camera_id)
    scene = session.get(CameraSceneReference, video.camera_id)
    revision, snapshot = configuration_snapshot(
        settings,
        to_record(camera_configuration) if camera_configuration else None,
        (
            SceneContext(version=scene.version, description=scene.description)
            if scene and scene.description
            else None
        ),
    )
    job = IndexingJob(
        video_id=video_id,
        requested_by=current.user_id,
        config_revision=revision,
        config_snapshot=snapshot,
        source_sha256=video.sha256,
    )
    session.add(job)
    session.flush()
    stage_revision(session, job, video)
    for position, stage in enumerate(StageName):
        session.add(JobStage(job_id=job.job_id, stage=stage.value, position=position))
    session.add(
        OutboxEvent(
            job_id=job.job_id,
            payload=QueueMessage(
                producer_version="recallcam-app/0.1.0", job_id=job.job_id
            ).model_dump(mode="json"),
        )
    )
    record_audit(
        session,
        actor_id=current.user_id,
        action="video.processing_requested",
        resource_type="video",
        resource_id=video_id,
        details={"job_id": str(job.job_id)},
    )
    session.commit()
    session.refresh(job)
    return job


def retry_processing(
    session: Session, job_id: UUID, current: Principal, settings: Settings
) -> IndexingJob:
    original = session.get(IndexingJob, job_id)
    if original is None:
        raise HTTPException(status_code=404, detail="Processing job not found.")
    video = visible_video(session, original.video_id, current, lock=True)
    job = session.scalar(
        select(IndexingJob)
        .where(IndexingJob.job_id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found.")
    if job.status in ACTIVE:
        return job
    if job.status != "failed":
        raise HTTPException(status_code=409, detail="Only failed processing jobs can be retried.")
    newer = session.scalar(
        select(IndexingJob.job_id)
        .where(
            IndexingJob.video_id == video.video_id,
            IndexingJob.enqueue_order > job.enqueue_order,
        )
        .limit(1)
    )
    if newer:
        raise HTTPException(status_code=409, detail="A newer job exists for this recording.")
    validate_source(video, settings)
    if job.source_sha256 != video.sha256:
        raise HTTPException(
            status_code=409, detail="The original has changed. Create a new processing job."
        )
    # Use the same PostgreSQL identity sequence as a newly submitted video.
    job.enqueue_order = text("DEFAULT")
    job.queued_at = func.clock_timestamp()
    job.started_at = None
    job.status, job.current_stage, job.last_error, job.finished_at = (
        "pending_publication",
        None,
        None,
        None,
    )
    outbox = session.scalar(
        select(OutboxEvent).where(OutboxEvent.job_id == job.job_id).with_for_update()
    )
    if outbox is None:
        session.add(
            OutboxEvent(
                job_id=job.job_id,
                payload=QueueMessage(
                    producer_version="recallcam-app/0.1.0", job_id=job.job_id
                ).model_dump(mode="json"),
            )
        )
    else:
        outbox.published_at, outbox.last_error = None, None
    # Completed stage/checkpoint and attempt history remain available to P03 recovery.
    for stage in session.scalars(
        select(JobStage).where(JobStage.job_id == job.job_id, JobStage.status == "failed")
    ):
        stage.status, stage.last_error = "pending", None
        stage.started_at = stage.finished_at = None
    record_audit(
        session,
        actor_id=current.user_id,
        action="video.processing_retry_requested",
        resource_type="video",
        resource_id=video.video_id,
        details={"job_id": str(job.job_id)},
    )
    session.commit()
    session.refresh(job)
    return job


def read_jobs(session: Session, job_ids: list[UUID], settings: Settings) -> list[JobRead]:
    """Read one queue page in one round trip, including global waiting positions."""
    if not job_ids:
        return []
    waiting = (
        select(
            IndexingJob.job_id,
            func.row_number().over(order_by=IndexingJob.enqueue_order).label("position"),
        )
        .where(IndexingJob.status.in_(("pending_publication", "queued")))
        .subquery()
    )
    latest = aliased(IndexingJob)
    latest_status = (
        select(latest.status)
        .where(latest.video_id == Video.video_id)
        .order_by(latest.enqueue_order.desc())
        .limit(1)
        .correlate(Video)
        .scalar_subquery()
    )
    attempts = (
        select(func.count())
        .select_from(JobAttempt)
        .where(JobAttempt.job_id == IndexingJob.job_id)
        .scalar_subquery()
    )
    rows = session.execute(
        select(
            IndexingJob,
            Video,
            Camera,
            Artifact,
            JobStage,
            waiting.c.position,
            attempts,
            latest_status,
            OutboxEvent.last_error,
        )
        .select_from(IndexingJob)
        .join(Video, Video.video_id == IndexingJob.video_id)
        .join(Camera, Camera.camera_id == Video.camera_id)
        .outerjoin(
            Artifact, and_(Artifact.video_id == Video.video_id, Artifact.kind == "thumbnail")
        )
        .outerjoin(
            JobStage,
            and_(
                JobStage.job_id == IndexingJob.job_id, JobStage.stage == IndexingJob.current_stage
            ),
        )
        .outerjoin(waiting, waiting.c.job_id == IndexingJob.job_id)
        .outerjoin(OutboxEvent, OutboxEvent.job_id == IndexingJob.job_id)
        .where(IndexingJob.job_id.in_(job_ids), Video.upload_state != "deleting")
    )
    store = None
    results = {}
    for job, video, camera, thumbnail, stage, position, count, status, error in rows:
        result = read_video(session, video, camera, indexing_status=status)
        if thumbnail:
            store = store or S3Storage(settings)
            result.thumbnail_url = store.signed_read(
                thumbnail.bucket, thumbnail.object_key, thumbnail.content_type
            )
        results[job.job_id] = JobRead(
            **configuration_summary(job.config_snapshot, job.config_revision),
            job_id=job.job_id,
            video=result,
            status=job.status,
            current_stage=job.current_stage,
            processed_units=stage.processed_units if stage else 0,
            total_units=stage.total_units if stage else None,
            unit=stage.unit if stage else None,
            position=position,
            attempts=count,
            last_error=job.last_error or (error if position else None),
            created_at=job.created_at,
            updated_at=job.updated_at,
        )
    return [results[key] for key in job_ids if key in results]


def read_job(session: Session, job_id: UUID, settings: Settings) -> JobRead:
    items = read_jobs(session, [job_id], settings)
    if not items:
        raise HTTPException(status_code=404, detail="Processing job not found.")
    return items[0]
