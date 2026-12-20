"""P15 retirement/deletion with synthetic jobs and scoped external-store doubles."""

import asyncio
from datetime import timedelta
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import test_text_indexing as p13
from pydantic import SecretStr
from sqlalchemy import func, select
from test_indexing_worker import Queue, save
from test_publication import make_claim, validation

from recallcam_backend.main import create_app
from recallcam_backend.security import TokenService
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.index_cleanup import index_collections
from recallcam_shared.database.models import (
    AuditEvent,
    IndexCleanupTask,
    IndexCollection,
    IndexRevision,
    PublishedIndex,
    TrackRecord,
    User,
    Video,
)
from recallcam_shared.indexes.qdrant import IndexPoint, QdrantError, QdrantIndex
from recallcam_shared.recording_deletion import mark_for_deletion, purge_marked_recording
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import StorageUnavailable
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import LostClaim
from recallcam_worker.fenced_index import FencedIndex, FencedStorage
from recallcam_worker.index_cleanup import clean_revision, sweep
from recallcam_worker.indexing_service import PUBLISH_REVISION
from recallcam_worker.pipeline import STAGES
from recallcam_worker.publication import ValidatedRevisionPublisher

qdrant = p13.qdrant


class Storage:
    def __init__(self):
        self.prefixes = []

    def delete_prefix(self, bucket, prefix):
        self.prefixes.append((bucket, prefix))


class Index:
    def __init__(self):
        self.deleted = []

    def delete(self, collection, *, video_id, revision_id):
        self.deleted.append((collection, video_id, revision_id))


def indexing(factory):
    claim = make_claim(factory, Queue())
    store = DurableCheckpoints(factory, claim, None)
    writer = store.started(claim.context, StageName.TEXT_EMBEDDINGS)
    writer.register_index_targets()
    return claim, store, writer


def mark(factory, claim, retention=None):
    with factory.begin() as session:
        video = session.get(Video, claim.context.video_id, with_for_update=True)
        mark_for_deletion(session, video, actor_id=None, retention_revision=retention)


def publish(factory, queue, video_id=None):
    claim = make_claim(factory, queue, video_id=video_id)
    store = DurableCheckpoints(factory, claim, ValidatedRevisionPublisher(claim))
    for stage in StageName:
        writer = store.started(claim.context, stage)
        if stage == StageName.TEXT_EMBEDDINGS:
            writer.register_index_targets()
        save(writer)
        store.completed(
            claim.context, stage, validation(claim) if stage == StageName.FINALIZE else None
        )
    return claim


def seed_track(factory, claim):
    with factory.begin() as session:
        video = session.get(Video, claim.context.video_id)
        session.add(
            TrackRecord(
                index_revision_id=claim.context.index_revision_id,
                video_id=video.video_id,
                track_id=1,
                camera_id=video.camera_id,
                object_class="person",
                t_start_abs=video.recording_start,
                t_end_abs=video.recording_end,
                confidence=1,
                record={"synthetic_cleanup_fixture": True},
            )
        )


def test_inventory_is_committed_before_writes_idempotent_and_stage_fenced(database):
    claim, store, writer = indexing(database)
    writer.register_index_targets()
    with database() as session:
        assert session.query(IndexCollection).count() == 4
        assert session.query(IndexCleanupTask).count() == 1
    action = Mock()
    writer.index_write(index_collections(claim.settings)[0], action)
    action.assert_called_once()
    with pytest.raises(ValueError):
        writer.index_write("unregistered_collection", action)
    save(writer)
    store.completed(claim.context, StageName.TEXT_EMBEDDINGS, None)
    with pytest.raises(ValueError):
        writer.index_write(index_collections(claim.settings)[0], action)
    with pytest.raises(ValueError):
        writer.artifact_write(action)
    assert action.call_count == 1


def test_production_store_wrappers_block_late_index_and_artifact_writes(database):
    claim, _, writer = indexing(database)
    index, storage = Mock(), Mock()
    fenced, artifacts = FencedIndex(index, writer), FencedStorage(storage, writer)
    name = index_collections(claim.settings)[0]
    fenced.ensure_dense(name, embedding_space="fixture", dimensions=3, model="fixture", version="1")
    index.ensure_dense.assert_called_once()
    mark(database, claim)
    with pytest.raises(LostClaim):
        fenced.upsert(name, [])
    with pytest.raises(LostClaim):
        artifacts.upload("fixture-path", "fixture", "fixture-key", "image/jpeg")
    index.upsert.assert_not_called()
    storage.upload.assert_not_called()


@pytest.mark.parametrize("retention", [None, 7])
def test_recording_deletion_waits_for_all_four_indexes_and_cascades(database, retention):
    claim, _, writer = indexing(database)
    mark(database, claim, retention)
    storage, index = Storage(), Index()
    with database.begin() as session:
        assert not purge_marked_recording(session, storage, claim.context.video_id, actor_id=None)
    assert storage.prefixes == []
    action = Mock()
    with pytest.raises(LostClaim):
        writer.index_write(index_collections(claim.settings)[0], action)
    with pytest.raises(LostClaim):
        writer.artifact_write(action)
    action.assert_not_called()
    assert clean_revision(database, index, storage, claim.context.index_revision_id)
    assert {entry[0] for entry in index.deleted} == set(index_collections(claim.settings))
    assert all(
        entry[1:] == (claim.context.video_id, claim.context.index_revision_id)
        for entry in index.deleted
    )
    assert storage.prefixes[-1][1] == f"videos/{claim.context.video_id}/"
    with database() as session:
        assert session.get(Video, claim.context.video_id) is None
        assert (
            session.query(IndexCleanupTask).count() == session.query(IndexCollection).count() == 0
        )


@pytest.mark.parametrize("state", ["staged", "published", "current-pointer"])
def test_active_and_current_published_revisions_cannot_be_cleaned(database, state):
    if state == "staged":
        claim, _, _ = indexing(database)
    else:
        claim = publish(database, Queue())
        if state == "current-pointer":
            with database.begin() as session:
                session.get(IndexRevision, claim.context.index_revision_id).state = "superseded"
    index, storage = Index(), Storage()
    assert not clean_revision(database, index, storage, claim.context.index_revision_id)
    assert index.deleted == storage.prefixes == []


def test_replacement_cleans_only_superseded_indexes_artifacts_and_rows(database):
    queue = Queue()
    old = publish(database, queue)
    seed_track(database, old)
    new = publish(database, queue, old.context.video_id)
    seed_track(database, new)
    index, storage = Index(), Storage()
    assert not clean_revision(database, index, storage, new.context.index_revision_id)
    assert clean_revision(database, index, storage, old.context.index_revision_id)
    assert all(item[2] == old.context.index_revision_id for item in index.deleted)
    assert storage.prefixes == [
        (
            old.context.source.bucket,
            f"videos/{old.context.video_id}/indexes/{old.context.index_revision_id}/",
        )
    ]
    with database() as session:
        assert (
            session.get(PublishedIndex, new.context.video_id).index_revision_id
            == new.context.index_revision_id
        )
        assert list(session.scalars(select(TrackRecord.index_revision_id))) == [
            new.context.index_revision_id
        ]
        assert session.get(IndexCleanupTask, old.context.index_revision_id).completed_at is not None
        assert session.get(Video, new.context.video_id) is not None
    assert not clean_revision(database, index, storage, old.context.index_revision_id)
    assert len(index.deleted) == 4


@pytest.mark.parametrize("failure", ["index", "storage"])
def test_failure_keeps_tombstone_inventory_and_retries_without_false_completion(
    database, failure, caplog
):
    claim, _, _ = indexing(database)
    mark(database, claim)
    index, storage = Index(), Storage()
    if failure == "index":
        index.delete = Mock(side_effect=[None, QdrantError("secret-provider-url")])
    else:
        storage.delete_prefix = Mock(side_effect=StorageUnavailable("secret-storage-url"))
    sweep(database, Settings(_env_file=None), Event(), index=index, storage=storage)
    with database() as session:
        task = session.get(IndexCleanupTask, claim.context.index_revision_id)
        assert task.completed_at is None and task.attempts == 1
        assert task.next_attempt_at > session.scalar(select(func.clock_timestamp()))
        assert "secret" not in task.last_error
        assert session.get(Video, claim.context.video_id).upload_state == "deleting"
        assert session.query(IndexCollection).count() == 4
    assert "secret" not in caplog.text
    with database.begin() as session:
        session.get(IndexCleanupTask, claim.context.index_revision_id).next_attempt_at = (
            func.now() - timedelta(seconds=1)
        )
    sweep(database, Settings(_env_file=None), Event(), index=Index(), storage=Storage())
    with database() as session:
        assert session.get(Video, claim.context.video_id) is None


def test_multiple_revisions_are_all_removed_before_original_and_metadata(database):
    queue = Queue()
    old = publish(database, queue)
    new = publish(database, queue, old.context.video_id)
    mark(database, new)
    index, storage = Index(), Storage()
    clean_revision(database, index, storage, old.context.index_revision_id)
    with database() as session:
        assert session.get(Video, new.context.video_id) is not None
    assert all(prefix != f"videos/{new.context.video_id}/" for _, prefix in storage.prefixes)
    clean_revision(database, index, storage, new.context.index_revision_id)
    with database() as session:
        assert session.get(Video, new.context.video_id) is None


@pytest.mark.parametrize(
    "body", [{"result": {"status": "acknowledged"}}, [], {"result": {"exists": "unknown"}}]
)
def test_qdrant_cleanup_requires_valid_existence_and_confirmed_completion(body):
    calls = []

    def respond(request):
        calls.append(request)
        if (
            request.url.path.endswith("/exists")
            and isinstance(body, dict)
            and body.get("result", {}).get("status") == "acknowledged"
        ):
            return httpx.Response(200, json={"result": {"exists": True}})
        return httpx.Response(200, json=body)

    client = httpx.Client(base_url="http://index.test", transport=httpx.MockTransport(respond))
    with pytest.raises(QdrantError):
        QdrantIndex(client).delete("fixture", video_id=uuid4(), revision_id=uuid4())
    client.close()


def test_real_qdrant_cleanup_keeps_other_video_and_revision_points(database, qdrant):
    index, names = qdrant
    claim, _, _ = indexing(database)
    name = "test_p15_" + uuid4().hex
    names.append(name)
    index.ensure_dense(
        name, embedding_space="p15-test", dimensions=3, model="synthetic", version="fixture/1"
    )
    payload = p13.chunk_payload(p13.sources()[0]).model_copy(
        update={
            "video_id": claim.context.video_id,
            "index_revision_id": claim.context.index_revision_id,
        }
    )
    other_revision = uuid4()
    points = [
        IndexPoint(uuid4(), payload, dense=[1, 0, 0]),
        IndexPoint(uuid4(), payload.model_copy(update={"video_id": uuid4()}), dense=[1, 0, 0]),
        IndexPoint(
            uuid4(),
            payload.model_copy(update={"index_revision_id": other_revision}),
            dense=[1, 0, 0],
        ),
    ]
    index.upsert(name, points)
    with database.begin() as session:
        # Extra throwaway destination isolates this real-service test from all shared collections.
        session.add(
            IndexCollection(index_revision_id=claim.context.index_revision_id, collection=name)
        )
    mark(database, claim)
    assert clean_revision(database, index, Storage(), claim.context.index_revision_id)
    assert set(index.retrieve(name, [p.point_id for p in points])) == {
        points[1].point_id,
        points[2].point_id,
    }


def test_delete_endpoint_acknowledges_pending_without_provider_requests(database, monkeypatch):
    claim, _, _ = indexing(database)
    settings = Settings(
        _env_file=None, jwt_signing_key=SecretStr("p15-test-key-with-at-least-32-bytes")
    )
    app = create_app(settings)
    tokens = TokenService(settings)
    app.state.session_factory, app.state.tokens = database, tokens
    with database() as session:
        admin = User(
            email=f"{uuid4()}@p15.test",
            display_name="P15 fixture",
            role="administrator",
            password_hash="unused",
        )
        session.add(admin)
        session.flush()
        token = tokens.create(admin)[0]
        session.commit()
    storage = Storage()
    monkeypatch.setattr("recallcam_backend.routes.videos.S3Storage", lambda _: storage)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.delete(
                f"/api/videos/{claim.context.video_id}",
                headers={"Authorization": "Bearer " + token},
            )
            assert response.status_code == 202 and response.json() == {"status": "pending"}

    asyncio.run(exercise())
    assert storage.prefixes == []
    with database() as session:
        assert session.get(Video, claim.context.video_id).upload_state == "deleting"
        assert session.query(AuditEvent).filter_by(action="video.deletion_requested").count() == 1
    assert PUBLISH_REVISION is None and all(stage.run is None for stage in STAGES)


def test_inflight_index_write_blocks_deletion_and_late_writes_cannot_recreate_points(database):
    """Independent PG connections; only a disposable random schema gets committed data."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from recallcam_shared.database.models import Base

    source = database.kw["bind"].engine
    schema = "p15_race_" + uuid4().hex
    with source.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        source.url, connect_args={"options": "-csearch_path=" + schema}, hide_parameters=True
    )
    entered, release, deletion_started = Event(), Event(), Event()
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        claim, _, writer = indexing(factory)
        name = index_collections(claim.settings)[0]
        order, deletion_pid = [], []

        def external_write():
            order.append("writing")
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release its external write.")
            order.append("write_finished")

        def delete_recording():
            with factory.begin() as session:
                deletion_pid.append(session.scalar(text("SELECT pg_backend_pid()")))
                deletion_started.set()
                video = session.get(Video, claim.context.video_id, with_for_update=True)
                mark_for_deletion(session, video, actor_id=None)
            order.append("deletion_committed")

        with ThreadPoolExecutor(max_workers=2) as pool:
            writing = pool.submit(writer.index_write, name, external_write)
            assert entered.wait(3)
            deleting = pool.submit(delete_recording)
            assert deletion_started.wait(3)
            blocked = False
            with engine.connect() as monitor:
                for _ in range(100):
                    blocked = monitor.scalar(
                        text(
                            "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = :pid"
                        ),
                        {"pid": deletion_pid[0]},
                    )
                    monitor.rollback()
                    if blocked:
                        break
                    Event().wait(0.02)
            release.set()
            writing.result(timeout=5)
            deleting.result(timeout=5)
            assert blocked, "Deletion must wait on the writer's PostgreSQL row lock."
        assert order == ["writing", "write_finished", "deletion_committed"]
        assert clean_revision(factory, Index(), Storage(), claim.context.index_revision_id)
        late = Mock()
        with pytest.raises(LostClaim):
            writer.index_write(name, late)
        late.assert_not_called()
    finally:
        release.set()
        engine.dispose()
        with source.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
