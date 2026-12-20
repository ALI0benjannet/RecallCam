"""Worker-only P15 cleanup. Destination inventory and tombstones survive outages."""

import logging
from datetime import timedelta
from threading import Event
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from recallcam_shared.database.models import (
    AuditEvent,
    CaptionOutputRecord,
    EventRecord,
    IndexCleanupTask,
    IndexCollection,
    IndexRevision,
    PublishedIndex,
    SummaryRecord,
    TrackRecord,
    Video,
)
from recallcam_shared.indexes.qdrant import QdrantError, QdrantIndex
from recallcam_shared.recording_deletion import purge_marked_recording
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable

logger = logging.getLogger(__name__)
BATCH_SIZE = 20


def eligible(revision: IndexRevision, video: Video, pointer: PublishedIndex | None) -> bool:
    return (pointer is None or pointer.index_revision_id != revision.index_revision_id) and (
        video.upload_state == "deleting" or revision.state in ("superseded", "revoked")
    )


def clean_revision(factory, index, storage, revision_id: UUID) -> bool:
    with factory.begin() as session:
        initial = session.get(IndexRevision, revision_id)
        if initial is None:
            return False
        video = session.get(Video, initial.video_id, with_for_update={"skip_locked": True})
        if video is None:
            return False
        revision = session.get(IndexRevision, revision_id, with_for_update=True)
        task = session.get(IndexCleanupTask, revision_id, with_for_update=True)
        now = session.scalar(select(func.clock_timestamp()))
        if (
            revision is None
            or task is None
            or task.completed_at is not None
            or task.next_attempt_at > now
            or not eligible(revision, video, session.get(PublishedIndex, video.video_id))
        ):
            return False
        collections = list(
            session.scalars(
                select(IndexCollection.collection)
                .where(IndexCollection.index_revision_id == revision_id)
                .order_by(IndexCollection.collection)
            )
        )
        # Inventory was committed before external writes. The same lock fences
        # old upserts, deletion and publication; no current revision can be purged.
        for collection in collections:
            index.delete(collection, video_id=video.video_id, revision_id=revision_id)
        storage.delete_prefix(
            revision.source_bucket, f"videos/{video.video_id}/indexes/{revision_id}/"
        )
        for model in (EventRecord, TrackRecord, CaptionOutputRecord, SummaryRecord):
            session.execute(delete(model).where(model.index_revision_id == revision_id))
        task.attempts += 1
        task.completed_at, task.last_error = now, None
        session.add(
            AuditEvent(
                actor_id=None,
                action="video.index_revision_cleaned",
                resource_type="video",
                resource_id=str(video.video_id),
                details={"index_revision_id": str(revision_id), "collections": len(collections)},
            )
        )
        session.flush()
        if video.upload_state == "deleting":
            purge_marked_recording(session, storage, video.video_id, actor_id=None)
        return True


def defer_cleanup(factory, revision_id: UUID) -> None:
    with factory.begin() as session:
        initial = session.get(IndexRevision, revision_id)
        if initial is None:
            return
        video = session.get(Video, initial.video_id, with_for_update=True)
        task = session.get(IndexCleanupTask, revision_id, with_for_update=True)
        if video is None or task is None or task.completed_at is not None:
            return
        task.attempts += 1
        task.next_attempt_at = session.scalar(select(func.clock_timestamp())) + timedelta(
            seconds=min(300, 5 * 2 ** min(task.attempts, 6))
        )
        task.last_error = "Index or stored-artifact cleanup failed. The worker will retry."


def sweep(factory, settings: Settings, stopped: Event, *, index=None, storage=None) -> None:
    with factory() as session:
        due = list(
            session.scalars(
                select(IndexCleanupTask.index_revision_id)
                .join(IndexRevision)
                .join(Video, Video.video_id == IndexRevision.video_id)
                .where(
                    IndexCleanupTask.completed_at.is_(None),
                    IndexCleanupTask.next_attempt_at <= func.clock_timestamp(),
                    or_(
                        Video.upload_state == "deleting",
                        IndexRevision.state.in_(("superseded", "revoked")),
                    ),
                )
                .order_by(IndexCleanupTask.next_attempt_at, IndexCleanupTask.index_revision_id)
                .limit(BATCH_SIZE)
            )
        )
    if not due or stopped.is_set():
        return
    own_client = index is None
    index = index or QdrantIndex.from_settings(settings, timeout=10)
    storage = storage or S3Storage(settings)
    try:
        for revision_id in due:
            if stopped.is_set():
                return
            try:
                clean_revision(factory, index, storage, revision_id)
            except (QdrantError, StorageUnavailable, SQLAlchemyError):
                defer_cleanup(factory, revision_id)
                logger.warning("Index retirement cleanup deferred for %s.", revision_id)
    finally:
        if own_client:
            index.close()


def run_index_cleanup(factory, settings: Settings, stopped: Event) -> None:
    while not stopped.is_set():
        try:
            sweep(factory, settings, stopped)
        except (SQLAlchemyError, QdrantError, StorageUnavailable):
            logger.warning("Index cleanup sweep unavailable; it will retry.")
        stopped.wait(settings.index_cleanup_interval_seconds)
