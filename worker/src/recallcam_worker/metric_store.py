"""Best-effort measurement writes, independent of checkpoint/publication transactions."""

from sqlalchemy import func, select, text

from recallcam_shared.database.models import JobAttempt, ProcessingMeasurement
from recallcam_shared.processing_metrics import AttemptMeasurement
from recallcam_worker.claims import Claim, locked_job


class MetricStore:
    def __init__(self, factory, claim: Claim):
        self.factory, self.claim = factory, claim

    def __call__(self, document: dict) -> None:
        report = AttemptMeasurement.model_validate(document)
        claim, ctx = self.claim, self.claim.context
        if (
            report.job_id,
            report.video_id,
            report.index_revision_id,
            report.config_revision,
            report.attempt,
        ) != (
            ctx.job_id,
            ctx.video_id,
            ctx.index_revision_id,
            ctx.config_revision,
            claim.attempt,
        ) or report.settings != claim.settings:
            raise ValueError("Measurement belongs to another execution.")
        with self.factory.begin() as session:
            session.execute(text("SET LOCAL statement_timeout = '2000ms'"))
            session.execute(text("SET LOCAL lock_timeout = '500ms'"))
            video, job = locked_job(session, ctx.video_id, ctx.job_id)
            if (
                video is None
                or job is None
                or video.upload_state != "ready"
                or job.video_id != video.video_id
                or job.config_revision != ctx.config_revision
                or job.index_revision_id != ctx.index_revision_id
                or job.source_sha256 != video.sha256
                or video.camera_id != ctx.camera_id
                or video.source_bucket != ctx.source.bucket
                or video.object_key != ctx.source.key
            ):
                return
            attempt = session.scalar(
                select(JobAttempt)
                .where(
                    JobAttempt.job_id == ctx.job_id,
                    JobAttempt.attempt == claim.attempt,
                    JobAttempt.claim_token == claim.token,
                )
                .with_for_update()
            )
            if attempt is None:
                return
            if report.queue_wait_seconds != attempt.queue_wait_seconds:
                raise ValueError("Measurement queue wait differs from admission.")
            now = session.scalar(select(func.clock_timestamp()))
            active = (
                job.status == "running"
                and attempt.status == "running"
                and attempt.lease_expires_at is not None
                and attempt.lease_expires_at > now
            )
            if report.status == "running" and not active:
                return
            if report.status == "succeeded" and attempt.status != "succeeded":
                return
            if report.status != "running" and not active and attempt.status == "running":
                return
            row = session.get(ProcessingMeasurement, attempt.attempt_id)
            if row is not None:
                previous = AttemptMeasurement.model_validate(row.report)
                if (
                    previous.report_id != report.report_id
                    or previous.elapsed_seconds > report.elapsed_seconds
                    or previous.status != "running"
                ):
                    return
                if row.report == report.model_dump(mode="json"):
                    return
                row.report = report.model_dump(mode="json")
            else:
                session.add(
                    ProcessingMeasurement(
                        attempt_id=attempt.attempt_id, report=report.model_dump(mode="json")
                    )
                )
