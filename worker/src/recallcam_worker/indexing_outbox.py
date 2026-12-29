"""Worker-only publication of durable indexing requests.

PostgreSQL owns jobs. The sorted set is a recoverable FIFO transport containing
only versioned QueueMessage JSON.
"""

import json
import logging
from datetime import UTC, datetime
from threading import Event
from uuid import UUID

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from recallcam_shared.contracts.jobs import QueueMessage
from recallcam_shared.database.models import IndexingJob, OutboxEvent, Video
from recallcam_shared.media_queue import redis_connection

INDEXING_QUEUE = "recallcam:indexing:waiting"
PAGE_SIZE = 100
WAITING = ("pending_publication", "queued")


def queue_member(payload: dict) -> str:
    """Canonical serialization makes re-publication idempotent."""
    message = QueueMessage.model_validate(payload)
    return json.dumps(message.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def publish_one(session, client, job_id: UUID) -> bool:
    """Caller commits the publication acknowledgement after this function.

    Lock video first, matching enqueue/deletion lock order. If Redis succeeds
    but DB commit fails, another pass writes exactly the same sorted-set member.
    """
    video_id = session.scalar(select(IndexingJob.video_id).where(IndexingJob.job_id == job_id))
    if video_id is None:
        return False
    video = session.scalar(select(Video).where(Video.video_id == video_id).with_for_update())
    job = session.scalar(select(IndexingJob).where(IndexingJob.job_id == job_id).with_for_update())
    if job is None or video is None or video.upload_state != "ready" or job.status not in WAITING:
        return False
    outbox = session.scalar(
        select(OutboxEvent).where(OutboxEvent.job_id == job_id).with_for_update()
    )
    if outbox is None:
        return False
    outbox.delivery_attempts += 1
    try:
        member = queue_member(outbox.payload)
        if QueueMessage.model_validate(outbox.payload).job_id != job.job_id:
            raise ValueError("Outbox job reference mismatch.")
        client.zadd(INDEXING_QUEUE, {member: job.enqueue_order})
    except (RedisError, ValueError) as exc:
        # Bounded, static diagnostics cannot expose Redis credentials or source paths.
        outbox.last_error = "Indexing queue publication failed. The worker will retry."
        if isinstance(exc, RedisError):
            raise
        return False
    outbox.published_at = outbox.published_at or datetime.now(UTC)
    outbox.last_error = None
    if job.status == "pending_publication":
        job.status = "queued"
    return True


def reconcile_indexing(factory, client, after: int = 0, scan_cursor: int = 0) -> tuple[int, int]:
    """Advance keyset pages so a long queue cannot starve its later jobs."""
    with factory() as session:
        pending = list(
            session.scalars(
                select(IndexingJob.job_id)
                .where(IndexingJob.status == "pending_publication")
                .order_by(IndexingJob.enqueue_order)
                .limit(PAGE_SIZE)
            )
        )
        page = session.execute(
            select(
                IndexingJob.job_id,
                IndexingJob.enqueue_order,
                OutboxEvent.payload,
                OutboxEvent.last_error,
            )
            .join(OutboxEvent)
            .where(IndexingJob.status == "queued", IndexingJob.enqueue_order > after)
            .order_by(IndexingJob.enqueue_order)
            .limit(PAGE_SIZE)
        ).all()

    # Prioritize new requests and avoid writing to healthy queue entries on every tick.
    for job_id in pending:
        if not _deliver(factory, client, job_id):
            return after, scan_cursor
    if page:
        members = [queue_member(row.payload) for row in page]
        scores = client.zmscore(INDEXING_QUEUE, members)
        for row, score in zip(page, scores, strict=True):
            if score != row.enqueue_order or row.last_error:
                if not _deliver(factory, client, row.job_id):
                    return after, scan_cursor
    after = page[-1].enqueue_order if len(page) == PAGE_SIZE else 0
    return after, _remove_stale(factory, client, scan_cursor)


def _deliver(factory, client, job_id: UUID) -> bool:
    with factory() as session:
        try:
            publish_one(session, client, job_id)
        except RedisError:
            # Persist the error and back off after the first connection failure.
            session.commit()
            return False
        session.commit()
        return True


def _remove_stale(factory, client, cursor: int) -> int:
    cursor, entries = client.zscan(INDEXING_QUEUE, cursor=cursor, count=PAGE_SIZE)
    candidates = {}
    for member, _ in entries:
        try:
            candidates[member] = QueueMessage.model_validate_json(member).job_id
        except ValidationError:
            client.zrem(INDEXING_QUEUE, member)
    if not candidates:
        return int(cursor)

    with factory() as session:
        waiting = {
            job_id: queue_member(payload)
            for job_id, payload in session.execute(
                select(IndexingJob.job_id, OutboxEvent.payload)
                .join(OutboxEvent)
                .where(
                    IndexingJob.job_id.in_(set(candidates.values())),
                    IndexingJob.status.in_(WAITING),
                )
            )
        }
    for member, job_id in candidates.items():
        # Admission compares the exact serialized member. A second encoding of
        # a waiting job can otherwise sit ahead of the canonical head forever.
        expected = waiting.get(job_id)
        if expected and member in (expected, expected.encode()):
            continue
        # Recheck under the job lock so a concurrent retry cannot lose its member.
        with factory() as session:
            status = session.scalar(
                select(IndexingJob.status).where(IndexingJob.job_id == job_id).with_for_update()
            )
            if status in WAITING:
                payload = session.scalar(
                    select(OutboxEvent.payload).where(OutboxEvent.job_id == job_id)
                )
                if payload is not None:
                    expected = queue_member(payload)
                    if member in (expected, expected.encode()):
                        continue
            client.zrem(INDEXING_QUEUE, member)
    return int(cursor)


def run_indexing_outbox(factory, settings, stopped: Event) -> None:
    after, cursor = 0, 0
    with redis_connection(settings) as client:
        while not stopped.is_set():
            try:
                after, cursor = reconcile_indexing(factory, client, after, cursor)
            except (RedisError, SQLAlchemyError, ValidationError):
                logging.warning("Indexing outbox unavailable; durable requests remain saved.")
            stopped.wait(5)
