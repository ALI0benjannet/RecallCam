"""Disposable services, synthetic source, model outputs and validation receipts."""

import asyncio
import hashlib
import multiprocessing
import os
import subprocess
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import httpx
import pytest
import test_text_indexing as p13
from redis import Redis
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from test_indexing_worker import enqueue, expire, save
from test_publication import validation

from recallcam_backend.main import create_app
from recallcam_backend.security import TokenService
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import (
    AuditEvent,
    Base,
    IndexingJob,
    JobAttempt,
    PublishedIndex,
    RetentionPolicy,
    User,
    Video,
)
from recallcam_shared.database.publication import stage_revision
from recallcam_shared.indexes.lexical import document_vector
from recallcam_shared.indexes.qdrant import IndexPoint, QdrantIndex
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage
from recallcam_worker import claims, indexing_outbox, indexing_service, retention
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import claim_next
from recallcam_worker.index_cleanup import sweep
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.pipeline import Stage
from recallcam_worker.publication import ValidatedRevisionPublisher

pytestmark = pytest.mark.skipif(
    os.getenv("RECALLCAM_TEST_DISPOSABLE_STACK") != "1",
    reason="Requires the check runner's disposable services",
)


@pytest.fixture
def committed(database):
    """Use real commits across independent connections without modifying public tables."""
    source = database.kw["bind"].engine
    schema = "lifecycle_" + uuid4().hex
    with source.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(source.url, connect_args={"options": "-csearch_path=" + schema})
    try:
        Base.metadata.create_all(engine)
        yield sessionmaker(engine, expire_on_commit=False), schema
    finally:
        engine.dispose()
        with source.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


@pytest.fixture
def queue(monkeypatch):
    key = "test:lifecycle:" + uuid4().hex
    for module in (claims, indexing_outbox, indexing_service):
        monkeypatch.setattr(module, "INDEXING_QUEUE", key)
    monkeypatch.setattr(indexing_service, "INDEXING_HEARTBEAT_KEY", key + ":heartbeat")
    with Redis.from_url(os.environ["RECALLCAM_TEST_REDIS_URL"], socket_timeout=3) as client:
        try:
            yield client
        finally:
            client.delete(key, key + ":heartbeat")


def interrupted_batch(schema, key, ready):
    engine = create_engine(
        os.environ["RECALLCAM_TEST_DATABASE_URL"],
        connect_args={"options": "-csearch_path=" + schema},
    )
    claims.INDEXING_QUEUE = indexing_service.INDEXING_QUEUE = key
    indexing_service.INDEXING_HEARTBEAT_KEY = key + ":heartbeat"

    def interrupt(ctx, writer):
        save(writer, total=2)

        def pause(session):
            session.get_one(Video, ctx.video_id).title = "uncommitted"
            session.flush()
            ready.set()
            Event().wait(60)

        save(writer, 1, 2, persist=pause)

    with Redis.from_url(os.environ["RECALLCAM_TEST_REDIS_URL"], socket_timeout=3) as redis:
        indexing_service.consume_once(
            sessionmaker(engine),
            redis,
            "interrupted",
            stages=tuple(Stage(name, interrupt) for name in StageName),
            publisher_factory=ValidatedRevisionPublisher,
        )


def test_process_death_and_redis_loss_preserve_fifo_and_committed_batch(committed, queue):
    factory, schema = committed
    first = enqueue(factory, queue)
    second = enqueue(factory, queue)
    with factory.begin() as session:
        job = session.get_one(IndexingJob, first)
        video_id = job.video_id
        stage_revision(session, job, session.get_one(Video, video_id))
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    child = ctx.Process(
        target=interrupted_batch, args=(schema, indexing_outbox.INDEXING_QUEUE, ready)
    )
    child.start()
    try:
        assert ready.wait(20), "Child did not enter batch transaction"
    finally:
        if child.is_alive():
            child.kill()
        child.join(10)
    assert child.exitcode is not None and child.exitcode < 0
    queue.delete(indexing_outbox.INDEXING_QUEUE)
    assert claim_next(factory, queue, "restart", enabled=True) == "running"
    expire(factory)
    assert claim_next(factory, queue, "restart", enabled=True) == "recovering"
    reconcile_indexing(factory, queue)

    def resume(context, writer):
        assert context.job_id == first
        if writer.stage == StageName.PREPARE:
            assert writer.checkpoint.batch_index == 0
            save(writer, 1, 2)
        else:
            save(writer)
        if writer.stage == StageName.FINALIZE:
            return validation(writer.claim)

    assert (
        indexing_service.consume_once(
            factory,
            queue,
            "restart",
            stages=tuple(Stage(name, resume) for name in StageName),
            publisher_factory=ValidatedRevisionPublisher,
        )
        == "idle"
    )
    with factory() as session:
        assert session.get_one(Video, video_id).title == "Test"
        assert session.get_one(IndexingJob, first).status == "succeeded"
        assert session.get_one(PublishedIndex, video_id).index_revision_id == job.index_revision_id
        assert list(
            session.scalars(
                select(JobAttempt.status)
                .where(JobAttempt.job_id == first)
                .order_by(JobAttempt.attempt)
            )
        ) == ["failed", "succeeded"]
        assert session.get_one(IndexingJob, second).status == "queued"


def publish(factory, claim, index, storage, collections):
    store = DurableCheckpoints(factory, claim, ValidatedRevisionPublisher(claim))
    ctx = claim.context
    key = f"videos/{ctx.video_id}/indexes/{ctx.index_revision_id}/fixture"
    point = IndexPoint(
        uuid4(),
        p13.chunk_payload(p13.sources()[0]).model_copy(
            update={"video_id": ctx.video_id, "index_revision_id": ctx.index_revision_id}
        ),
        dense=[1, 0, 0],
    )
    for stage in StageName:
        writer = store.started(ctx, stage)
        if stage == StageName.TEXT_EMBEDDINGS:
            writer.register_index_targets()
            lexical = IndexPoint(point.point_id, point.payload, sparse=document_vector("fixture"))
            for name in collections:
                item = lexical if name == collections[-1] else point
                writer.index_write(name, lambda n=name, p=item: index.upsert(n, [p]))
            storage.client.put_object(Bucket=ctx.source.bucket, Key=key, Body=b"fixture")
        save(writer)
        store.completed(ctx, stage, validation(claim) if stage == StageName.FINALIZE else None)
    return key, point.point_id


@pytest.mark.parametrize("by_retention", [False, True])
def test_admin_reprocess_and_purge(committed, queue, monkeypatch, by_retention, tmp_path):
    source = tmp_path / "test.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=640x480:rate=25:duration=10",
            "-c:v",
            "mpeg4",
            str(source),
        ],
        check=True,
        timeout=20,
    )
    content = source.read_bytes()
    factory, _ = committed
    settings = Settings(_env_file=None)
    storage = S3Storage(settings)
    bucket = settings.s3_bucket
    # Reuse the P03 fixture's resolved profile and camera, discarding its dummy job.
    dummy = enqueue(factory, queue)
    with factory.begin() as session:
        job = session.get_one(IndexingJob, dummy)
        config = (job.config_revision, job.config_snapshot)
        video = session.get_one(Video, job.video_id)
        video_id = video.video_id
        prefix = f"videos/{video_id}/"
        original = prefix + "original.mp4"
        video.source_bucket, video.object_key = bucket, original
        video.expected_byte_size = video.byte_size = len(content)
        video.sha256 = hashlib.sha256(content).hexdigest()
        video.recording_start = datetime.now(UTC) - timedelta(days=10)
        video.recording_end = video.recording_start + timedelta(seconds=10)
        session.delete(job)
        admin = User(
            email=f"{uuid4()}@test.invalid",
            display_name="Test",
            password_hash="fixture",
            role="administrator",
        )
        session.add(admin)
        session.flush()
        token = TokenService(settings).create(admin)[0]
    monkeypatch.setattr(
        "recallcam_backend.services.indexing_jobs.configuration_snapshot", lambda *_: config
    )
    app = create_app(settings)
    app.state.session_factory = factory
    app.state.tokens = TokenService(settings)
    suffix = uuid4().hex
    collections = tuple(
        f"lifecycle_{kind}_{suffix}" for kind in ("visual", "caption", "summary", "lexical")
    )
    monkeypatch.setattr(
        "recallcam_shared.database.index_cleanup.index_collections", lambda _: collections
    )
    index = QdrantIndex.from_settings(settings, timeout=10)

    async def requests(method, path, count=1):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer " + token},
        ) as client:
            results = await asyncio.gather(*(client.request(method, path) for _ in range(count)))
            assert all(r.status_code == 202 for r in results), [r.status_code for r in results]
            return [r.json() for r in results]

    def process():
        results = asyncio.run(requests("POST", f"/api/videos/{video_id}/process", 2))
        assert results[0]["job_id"] == results[1]["job_id"]
        reconcile_indexing(factory, queue)
        claim = claim_next(factory, queue, "fixture", enabled=True)
        assert str(claim.context.job_id) == results[0]["job_id"]
        return claim

    try:
        storage.upload(source, bucket, original, "video/mp4")
        index.ensure_lexical(collections[-1])
        for name in collections[:-1]:
            index.ensure_dense(
                name,
                embedding_space="fixture",
                dimensions=3,
                model="fixture",
                version="fixture/1",
            )
        first = process()
        old, old_point = publish(factory, first, index, storage, collections)
        second = process()
        assert first.context.index_revision_id != second.context.index_revision_id
        store = DurableCheckpoints(factory, second, None)
        store.started(second.context, StageName.PREPARE)
        store.failed(second.context, StageName.PREPARE, ValueError("fixture failure"))
        with factory() as session:
            assert (
                session.get_one(PublishedIndex, video_id).index_revision_id
                == first.context.index_revision_id
            )
        asyncio.run(requests("POST", f"/api/jobs/{second.context.job_id}/retry"))
        reconcile_indexing(factory, queue)
        retry = claim_next(factory, queue, "retry", enabled=True)
        assert retry.attempt == 2 and retry.context == second.context
        current, new_point = publish(factory, retry, index, storage, collections)
        sweep(factory, settings, Event(), index=index, storage=storage)
        assert not storage.exists(bucket, old)
        assert storage.exists(bucket, current)
        restored = tmp_path / "restored.mp4"
        storage.download(bucket, original, restored, len(content))
        assert restored.read_bytes() == content
        for collection in collections:
            assert set(index.retrieve(collection, [old_point, new_point])) == {new_point}
        with factory.begin() as session:
            assert (
                session.get_one(PublishedIndex, video_id).index_revision_id
                == retry.context.index_revision_id
            )
            if by_retention:
                session.add(RetentionPolicy(id=1, enabled=True, retention_days=2))
        if by_retention:
            retention.sweep(factory, settings, Event())
        else:
            assert asyncio.run(requests("DELETE", f"/api/videos/{video_id}")) == [
                {"status": "pending"}
            ]
        with factory() as session:
            assert session.get(PublishedIndex, video_id) is None
            assert session.get_one(Video, video_id).upload_state == "deleting"
        assert storage.exists(bucket, original)
        sweep(factory, settings, Event(), index=index, storage=storage)
        reconcile_indexing(factory, queue)
        assert queue.zcard(indexing_outbox.INDEXING_QUEUE) == 0
        for collection in collections:
            assert not index.retrieve(collection, [new_point])
        assert not storage.exists(bucket, original) and not storage.exists(bucket, current)
        with factory() as session:
            assert session.get(Video, video_id) is None
            assert session.scalar(select(JobAttempt)) is None
            audit = session.scalars(
                select(AuditEvent).where(AuditEvent.action == "video.deleted")
            ).one()
            assert audit.details["reason"] == ("retention" if by_retention else "manual")
    finally:
        for collection in collections:
            index._client.delete(f"/collections/{collection}")
        index.close()
        storage.delete_prefix(bucket, prefix)
