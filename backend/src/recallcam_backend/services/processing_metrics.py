"""Read-only administrator history. Measurement gaps never imply successful work."""

from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import (
    Camera,
    IndexingJob,
    JobAttempt,
    ProcessingMeasurement,
    Video,
)
from recallcam_shared.processing_metrics import (
    AttemptHistory,
    AttemptMeasurement,
    ProcessingHistory,
    StageHistory,
)


def read_processing_history(session: Session, *, page: int, page_size: int) -> ProcessingHistory:
    session.execute(text("SET LOCAL statement_timeout = '2000ms'"))
    scope = (
        select(JobAttempt, IndexingJob, Video, Camera)
        .join(IndexingJob, JobAttempt.job_id == IndexingJob.job_id)
        .join(Video, IndexingJob.video_id == Video.video_id)
        .join(Camera, Video.camera_id == Camera.camera_id)
        .where(Video.upload_state != "deleting")
    )
    total = session.scalar(select(func.count()).select_from(scope.subquery())) or 0
    rows = session.execute(
        scope.add_columns(ProcessingMeasurement)
        .outerjoin(ProcessingMeasurement, ProcessingMeasurement.attempt_id == JobAttempt.attempt_id)
        .order_by(JobAttempt.started_at.desc(), JobAttempt.attempt_id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    now = datetime.now(UTC)
    items = []
    for attempt, job, video, camera, saved in rows:
        item = AttemptHistory(
            attempt_id=attempt.attempt_id,
            job_id=job.job_id,
            video_id=video.video_id,
            video_title=video.title,
            camera_name=camera.name,
            attempt=attempt.attempt,
            status=attempt.status,
            measurement_state="unavailable",
            started_at=attempt.started_at,
            finished_at=attempt.finished_at,
        )
        if saved is not None:
            try:
                report = AttemptMeasurement.model_validate(saved.report)
                if (
                    report.job_id,
                    report.video_id,
                    report.index_revision_id,
                    report.config_revision,
                    report.attempt,
                ) != (
                    job.job_id,
                    video.video_id,
                    job.index_revision_id,
                    job.config_revision,
                    attempt.attempt,
                ):
                    raise ValueError("Measurement scope mismatch")
                if report.settings.config_revision != job.config_revision:
                    raise ValueError("Measurement configuration mismatch")
                active = (
                    attempt.status == "running"
                    and job.status == "running"
                    and attempt.lease_expires_at is not None
                    and attempt.lease_expires_at > now
                )
                item.measurement_state = (
                    "in_progress"
                    if report.status == "running" and active
                    else (
                        "incomplete"
                        if report.status in ("running", "lost_claim")
                        or (report.status == "succeeded" and attempt.status != "succeeded")
                        or (report.status == "interrupted" and attempt.status != "failed")
                        else "recorded"
                    )
                )
                item.recorded_at = saved.updated_at
                item.elapsed_seconds, item.worker_cpu_seconds = (
                    report.elapsed_seconds,
                    report.worker_cpu_seconds,
                )
                values = [
                    stage.max_sampled_worker_rss_bytes
                    for stage in report.stages.values()
                    if stage.max_sampled_worker_rss_bytes is not None
                ]
                item.max_sampled_worker_rss_bytes = max(values) if values else None
                item.environment = report.environment
                item.models = {
                    name: getattr(report.settings, name)
                    for name in (
                        "cv_model",
                        "tracker",
                        "visual_embedding_model",
                        "text_embedding_model",
                        "vlm_model",
                        "llm_model",
                    )
                }
                item.stages = [
                    StageHistory(name=name, **report.stages[name].model_dump())
                    for name in StageName
                    if name in report.stages
                ]
            except (ValueError, TypeError):
                pass  # Damaged/missing measurements remain unavailable; never expose raw reports.
        items.append(item)
    return ProcessingHistory(
        served_at=now, items=items, total=total, page=page, page_size=page_size
    )
