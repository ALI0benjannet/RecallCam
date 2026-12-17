"""Queue recovery checks. Database cases opt in to a disposable PostgreSQL URL."""

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from redis.exceptions import RedisError
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.jobs import QueueMessage
from recallcam_shared.database.models import Camera, IndexingJob, OutboxEvent, Video
from recallcam_shared.recording_deletion import mark_for_deletion
from recallcam_worker.indexing_outbox import (
    INDEXING_QUEUE,
    publish_one,
    queue_member,
    reconcile_indexing,
)


class FakeRedis:
    def __init__(self):
        self.entries = {}
        self.fail = False

    def zadd(self, key, mapping):
        assert key == INDEXING_QUEUE
        if self.fail:
            raise RedisError("unavailable")
        self.entries.update(mapping)

    def zmscore(self, key, members):
        return [self.entries.get(member) for member in members]

    def zscan(self, key, cursor=0, count=100):
        return 0, list(self.entries.items())

    def zrem(self, key, member):
        self.entries.pop(member, None)


def payload(job_id):
    return QueueMessage(producer_version="test/1.0", job_id=job_id).model_dump(mode="json")


def test_message_serialization_is_stable_and_contains_no_media():
    data = payload(uuid4())
    assert queue_member(data) == queue_member(dict(reversed(list(data.items()))))
    assert set(json.loads(queue_member(data))) == {"schema_version", "producer_version", "job_id"}


@pytest.fixture
def database():
    url = os.environ.get("RECALLCAM_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RECALLCAM_TEST_DATABASE_URL to an isolated migrated PostgreSQL database.")
    engine = create_engine(url)
    with engine.connect() as connection:
        transaction = connection.begin()
        factory = sessionmaker(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield factory
        finally:
            transaction.rollback()
    engine.dispose()


def make_job(factory):
    with factory() as session:
        camera = Camera(name="Test", timezone="UTC")
        session.add(camera)
        session.flush()
        start = datetime.now(UTC)
        video = Video(
            camera_id=camera.camera_id,
            title="Test",
            original_filename="test.mp4",
            content_type="video/mp4",
            expected_byte_size=100,
            byte_size=100,
            sha256="a" * 64,
            source_bucket="test",
            object_key=f"videos/{uuid4()}/original.mp4",
            recording_start=start,
            recording_end=start + timedelta(seconds=10),
            recording_timezone="UTC",
            upload_state="ready",
            metadata_state="ready",
            duration_seconds=10,
            width=640,
            height=480,
            frame_rate=25,
        )
        session.add(video)
        session.flush()
        job = IndexingJob(
            video_id=video.video_id,
            config_revision="test-v1",
            config_snapshot={},
            source_sha256=video.sha256,
        )
        session.add(job)
        session.flush()
        event = OutboxEvent(job_id=job.job_id, payload=payload(job.job_id))
        session.add(event)
        session.commit()
        return job.job_id, video.video_id


def test_dispatch_replay_and_redis_loss_preserve_one_fifo_entry(database):
    job_id, _ = make_job(database)
    client = FakeRedis()
    reconcile_indexing(database, client)
    with database() as session:
        job = session.get(IndexingJob, job_id)
        assert job.status == "queued"
        assert list(client.entries.values()) == [job.enqueue_order]
        assert session.query(OutboxEvent).filter_by(job_id=job_id).one().published_at
    reconcile_indexing(database, client)
    assert len(client.entries) == 1
    with database() as session:
        assert session.query(OutboxEvent).filter_by(job_id=job_id).one().delivery_attempts == 1
    client.entries.clear()
    reconcile_indexing(database, client)
    assert len(client.entries) == 1


def test_redis_failure_keeps_request_durable_for_retry(database):
    job_id, _ = make_job(database)
    client = FakeRedis()
    client.fail = True
    reconcile_indexing(database, client)
    with database() as session:
        assert session.get(IndexingJob, job_id).status == "pending_publication"
        outbox = session.query(OutboxEvent).filter_by(job_id=job_id).one()
        assert outbox.delivery_attempts == 1 and outbox.last_error and not outbox.published_at
    client.fail = False
    reconcile_indexing(database, client)
    assert len(client.entries) == 1


def test_acknowledgement_never_regresses_running_job(database):
    job_id, _ = make_job(database)
    client = FakeRedis()
    with database() as session:
        session.get(IndexingJob, job_id).status = "running"
        session.commit()
    with database() as session:
        assert not publish_one(session, client, job_id)
        session.commit()
        assert session.get(IndexingJob, job_id).status == "running"
    assert not client.entries


def test_deletion_invalidates_job_and_worker_removes_queue_reference(database):
    job_id, video_id = make_job(database)
    client = FakeRedis()
    reconcile_indexing(database, client)
    with database() as session:
        video = session.get(Video, video_id, with_for_update=True)
        mark_for_deletion(session, video, actor_id=None)
        session.commit()
        assert session.get(IndexingJob, job_id).status == "failed"
    reconcile_indexing(database, client)
    assert not client.entries
    with database() as session:
        session.delete(session.get(Video, video_id))
        session.commit()
        assert session.get(IndexingJob, job_id) is None
        assert not session.query(OutboxEvent).filter_by(job_id=job_id).count()


def test_database_rejects_duplicate_active_jobs(database):
    _, video_id = make_job(database)
    with database() as session:
        session.add(
            IndexingJob(
                video_id=video_id,
                config_revision="test-v1",
                config_snapshot={},
                source_sha256="a" * 64,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_keyset_replay_reaches_later_jobs(database, monkeypatch):
    make_job(database)
    make_job(database)
    monkeypatch.setattr("recallcam_worker.indexing_outbox.PAGE_SIZE", 1)
    client = FakeRedis()
    after, cursor = reconcile_indexing(database, client)
    assert len(client.entries) == 1
    after, cursor = reconcile_indexing(database, client, after, cursor)
    assert len(client.entries) == 2
    assert after > 0
    # Clear the second queued reference and verify the repair cursor reaches it.
    del client.entries[max(client.entries, key=client.entries.get)]
    after, cursor = reconcile_indexing(database, client, after, cursor)
    assert len(client.entries) == 2
    after, _ = reconcile_indexing(database, client, after, cursor)
    assert after == 0


def test_real_redis_fifo_repair_and_removal(database, monkeypatch):
    """Use a private, randomly named key on an opt-in disposable instance."""
    from redis import Redis

    from recallcam_worker import indexing_outbox

    url = os.environ.get("RECALLCAM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RECALLCAM_TEST_REDIS_URL to a disposable Redis instance.")
    key = f"recallcam:test:{uuid4()}"
    monkeypatch.setattr(indexing_outbox, "INDEXING_QUEUE", key)
    first, _ = make_job(database)
    second, _ = make_job(database)
    with Redis.from_url(url, socket_timeout=2) as client:
        try:
            reconcile_indexing(database, client)
            members = client.zrange(key, 0, -1)
            assert [QueueMessage.model_validate_json(x).job_id for x in members] == [first, second]
            client.zrem(key, members[0])
            reconcile_indexing(database, client)
            assert client.zrange(key, 0, -1) == members
            with database() as session:
                session.get(IndexingJob, first).status = "running"
                session.commit()
            reconcile_indexing(database, client)
            assert client.zrange(key, 0, -1) == members[1:]
        finally:
            client.delete(key)
