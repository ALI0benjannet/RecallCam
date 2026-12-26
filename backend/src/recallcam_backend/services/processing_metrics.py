"""Read-only administrator history. Measurement gaps never imply successful work."""

from datetime import UTC, datetime, timedelta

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
    JobProcessingTotals,
    ProcessingActivity,
    ProcessingHistory,
    StageHistory,
    StageProcessingTotals,
    merge_model_calls,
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
    rows = list(
        session.execute(
            scope.add_columns(ProcessingMeasurement)
            .outerjoin(
                ProcessingMeasurement, ProcessingMeasurement.attempt_id == JobAttempt.attempt_id
            )
            .order_by(JobAttempt.started_at.desc(), JobAttempt.attempt_id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    now = datetime.now(UTC)
    # Fetch all attempts only for jobs on this page. Totals cannot depend on page size.
    job_ids = {job.job_id for _, job, _, _, _ in rows}
    grouped = {}
    jobs = {}
    if job_ids:
        for attempt, job, video, camera, saved in session.execute(
            scope.add_columns(ProcessingMeasurement)
            .outerjoin(
                ProcessingMeasurement, ProcessingMeasurement.attempt_id == JobAttempt.attempt_id
            )
            .where(IndexingJob.job_id.in_(job_ids))
        ):
            grouped.setdefault(job.job_id, {})[attempt.attempt_id] = _attempt_history(
                attempt, job, video, camera, saved, now
            )
            jobs[job.job_id] = job
    totals = {
        key: aggregate_job(jobs[key], list(attempts.values()), now)
        for key, attempts in grouped.items()
    }
    items = []
    for attempt, job, _, _, _ in rows:
        item = grouped.get(job.job_id, {}).get(attempt.attempt_id)
        if item is not None:
            item.job_totals = totals[job.job_id]
            items.append(item)
    return ProcessingHistory(
        served_at=now,
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        activity=read_activity(session, now),
    )


def read_activity(session: Session, now: datetime) -> ProcessingActivity:
    """Canonical 24-hour activity, independent of report availability and pagination."""
    since = now - timedelta(hours=24)
    attempts, retries = session.execute(
        select(func.count(), func.count().filter(JobAttempt.attempt > 1))
        .select_from(JobAttempt)
        .join(IndexingJob, JobAttempt.job_id == IndexingJob.job_id)
        .join(Video, IndexingJob.video_id == Video.video_id)
        .where(
            Video.upload_state != "deleting",
            JobAttempt.started_at >= since,
            JobAttempt.started_at <= now,
        )
    ).one()
    succeeded, failed = session.execute(
        select(
            func.count().filter(IndexingJob.status == "succeeded"),
            func.count().filter(IndexingJob.status == "failed"),
        )
        .select_from(IndexingJob)
        .join(Video, IndexingJob.video_id == Video.video_id)
        .where(
            Video.upload_state != "deleting",
            IndexingJob.finished_at >= since,
            IndexingJob.finished_at <= now,
        )
    ).one()
    return ProcessingActivity(
        since=since,
        until=now,
        attempts_started=attempts,
        retry_attempts_started=retries,
        jobs_succeeded=succeeded,
        jobs_failed=failed,
    )


def _attempt_history(attempt, job, video, camera, saved, now):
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
        queue_wait_seconds=attempt.queue_wait_seconds,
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
            item.model_calls = report.model_calls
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
    return item


def _sum_known(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _duration(start, end):
    return (end - start).total_seconds() if start is not None and end >= start else None


def aggregate_job(job, attempts: list[AttemptHistory], now: datetime) -> JobProcessingTotals:
    """Sum observed work once per attempt; never infer CPU/work from crashed lease time."""
    measured = [item for item in attempts if item.elapsed_seconds is not None]
    gaps = any(item.measurement_state in ("incomplete", "unavailable") for item in attempts)
    terminal = job.status in ("succeeded", "failed")
    state = (
        "unavailable"
        if not measured
        else "partial" if gaps else "complete" if terminal else "in_progress"
    )
    stages = []
    for name in StageName:
        samples = [
            stage
            for item in attempts
            for stage in item.stages
            if stage.name == name and stage.status != "skipped_completed"
        ]
        if samples:
            stages.append(
                StageProcessingTotals(
                    name=name,
                    measured_attempts=len(samples),
                    elapsed_seconds=_sum_known(stage.elapsed_seconds for stage in samples),
                    worker_cpu_seconds=_sum_known(stage.worker_cpu_seconds for stage in samples),
                )
            )
    rss = [
        item.max_sampled_worker_rss_bytes for item in attempts if item.max_sampled_worker_rss_bytes
    ]
    return JobProcessingTotals(
        index_revision_id=job.index_revision_id,
        status=job.status,
        attempt_count=len(attempts),
        measured_attempt_count=len(measured),
        measurement_state=state,
        measured_processing_seconds=_sum_known(item.elapsed_seconds for item in attempts),
        measured_worker_cpu_seconds=_sum_known(item.worker_cpu_seconds for item in attempts),
        max_sampled_worker_rss_bytes=max(rss) if rss else None,
        queue_wait_seconds=_sum_known(item.queue_wait_seconds for item in attempts),
        queue_wait_measured_attempts=sum(item.queue_wait_seconds is not None for item in attempts),
        pending_queue_wait_seconds=(
            _duration(job.queued_at, now)
            if job.status in ("pending_publication", "queued")
            else None
        ),
        turnaround_seconds=(
            _duration(job.created_at, job.finished_at)
            if terminal and job.finished_at is not None
            else _duration(job.created_at, now) if not terminal else None
        ),
        stages=stages,
        model_calls=(
            merge_model_calls(
                [item.model_calls for item in attempts if item.model_calls is not None]
            )
            if any(item.model_calls is not None for item in attempts)
            else None
        ),
        model_call_measured_attempts=sum(item.model_calls is not None for item in attempts),
    )
