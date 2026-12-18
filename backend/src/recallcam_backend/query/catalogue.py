"""PostgreSQL implementation of R04's existing catalogue interface. No fixture fallback."""

from dataclasses import dataclass

from sqlalchemy import and_, case, select
from sqlalchemy.orm import Session, sessionmaker

from recallcam_backend.query.authorization import Catalogue, RecordingState
from recallcam_shared.database.models import (
    Camera,
    IndexingJob,
    IndexRevision,
    PublishedIndex,
    Video,
)


def load_catalogue(session: Session) -> Catalogue:
    camera_ids = frozenset(session.scalars(select(Camera.camera_id)))
    visible = and_(
        Video.upload_state == "ready",
        Video.metadata_state == "ready",
        IndexRevision.state == "published",
        IndexingJob.status == "succeeded",
        IndexRevision.source_sha256 == Video.sha256,
        IndexRevision.source_sha256 == IndexingJob.source_sha256,
        IndexRevision.config_revision == IndexingJob.config_revision,
        IndexRevision.camera_id == Video.camera_id,
        IndexRevision.source_bucket == Video.source_bucket,
        IndexRevision.source_key == Video.object_key,
        IndexRevision.recording_start == Video.recording_start,
        IndexRevision.recording_end == Video.recording_end,
    )
    # Select scalar columns for fresh reads, even if the session has cached ORM entities.
    rows = session.execute(
        select(
            Video.video_id,
            Video.camera_id,
            Video.upload_state,
            case((visible, PublishedIndex.index_revision_id), else_=None).label(
                "published_revision_id"
            ),
        )
        .outerjoin(PublishedIndex, PublishedIndex.video_id == Video.video_id)
        .outerjoin(
            IndexRevision,
            and_(
                IndexRevision.video_id == PublishedIndex.video_id,
                IndexRevision.index_revision_id == PublishedIndex.index_revision_id,
            ),
        )
        .outerjoin(IndexingJob, IndexingJob.index_revision_id == IndexRevision.index_revision_id)
    )
    return Catalogue(camera_ids, {row.video_id: RecordingState(**row._mapping) for row in rows})


@dataclass(frozen=True)
class PostgresCatalogue:
    """Inject into R04/R09's existing callable. Each call opens a fresh read transaction."""

    factory: sessionmaker

    def __call__(self) -> Catalogue:
        with self.factory() as session:
            return load_catalogue(session)
