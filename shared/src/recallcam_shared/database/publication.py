"""Publication metadata helpers. Callers hold the video/job locks and own the transaction."""

from uuid import UUID

from sqlalchemy import delete, func, update
from sqlalchemy.orm import Session

from recallcam_shared.database.models import IndexingJob, IndexRevision, PublishedIndex, Video


class PublicationError(ValueError):
    """A source snapshot or revision cannot be published."""


def stage_revision(session: Session, job: IndexingJob, video: Video) -> IndexRevision:
    if job.video_id != video.video_id or job.source_sha256 != video.sha256 or not video.object_key:
        raise PublicationError("The job does not match the recording source.")
    existing = session.get(IndexRevision, job.index_revision_id)
    if existing is not None:
        if existing.video_id != video.video_id:
            raise PublicationError("Revision ownership mismatch.")
        return existing
    revision = IndexRevision(
        index_revision_id=job.index_revision_id,
        video_id=video.video_id,
        camera_id=video.camera_id,
        source_sha256=job.source_sha256,
        source_bucket=video.source_bucket,
        source_key=video.object_key,
        config_revision=job.config_revision,
        recording_start=video.recording_start,
        recording_end=video.recording_end,
    )
    session.add(revision)
    session.flush()
    return revision


def revoke_publication(session: Session, video_id: UUID) -> None:
    session.execute(delete(PublishedIndex).where(PublishedIndex.video_id == video_id))
    session.execute(
        update(IndexRevision)
        .where(IndexRevision.video_id == video_id, IndexRevision.state == "published")
        .values(state="revoked", revoked_at=func.now())
    )


def snapshot_matches(revision: IndexRevision, job: IndexingJob, video: Video) -> bool:
    return (
        revision.video_id == job.video_id == video.video_id
        and revision.index_revision_id == job.index_revision_id
        and revision.source_sha256 == job.source_sha256 == video.sha256
        and revision.config_revision == job.config_revision
        and revision.camera_id == video.camera_id
        and revision.source_bucket == video.source_bucket
        and revision.source_key == video.object_key
        and revision.recording_start == video.recording_start
        and revision.recording_end == video.recording_end
    )
