"""P03 orchestration using synthetic stage handlers and no model or video inference."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import select, text
from test_indexing_outbox import FakeRedis, make_job

from recallcam_backend.routes.jobs import read_consumer
from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.database.models import IndexingJob, JobAttempt, JobStage, Video
from recallcam_shared.processing_profiles import capture_configuration
from recallcam_shared.recording_deletion import mark_for_deletion
from recallcam_shared.settings import Settings
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import CLAIM_LOCK, Claim, LostClaim, claim_next, renew
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.indexing_service import consume_once
from recallcam_worker.pipeline import Stage


class Queue(FakeRedis):
    def zrange(self, key, start, stop, withscores):
        assert (start, stop, withscores) == (0, 0, True)
        return sorted(self.entries.items(), key=lambda item: item[1])[:1]

    def set(self, key, state, ex):
        self.state = state


def fixture(name):
    return json.loads(
        (Path(__file__).parent / "contracts" / "fixtures" / f"{name}.json").read_text()
    )


def enqueue(factory, client):
    job_id, video_id = make_job(factory)
    with factory.begin() as session:
        job = session.get(IndexingJob, job_id)
        camera = fixture("camera_configuration")
        camera["camera_id"] = str(session.get(Video, video_id).camera_id)
        config = fixture("config")
        job.config_revision, job.config_snapshot = capture_configuration(
            Settings(
                _env_file=None,
                vlm_model_id=config["vlm_model"]["model_id"],
                llm_model_id=config["llm_model"]["model_id"],
            ),
            CameraConfiguration.model_validate(camera),
            ProcessingConfig.model_validate(config),
        )
        for position, stage in enumerate(StageName):
            session.add(JobStage(job_id=job_id, stage=stage, position=position))
    reconcile_indexing(factory, client)
    return job_id


def expire(factory):
    with factory.begin() as session:
        attempt = session.query(JobAttempt).filter_by(status="running").one()
        attempt.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)


def save(writer, index=0, total=1, persist=None):
    writer.save(
        index,
        StorageReference(bucket="fixture", key=f"batches/{index}.json"),
        processed=index + 1,
        total=total,
        unit="records",
        persist=persist,
    )


def test_incomplete_handlers_or_snapshot_consume_no_attempt(database):
    client = Queue()
    job_id, _ = make_job(database)
    reconcile_indexing(database, client)
    assert consume_once(database, client, "one") == client.state == "waiting_for_stages"
    assert claim_next(database, client, "one", enabled=True) == "waiting_for_configuration"
    with database() as session:
        assert session.get(IndexingJob, job_id).status == "queued"
        assert session.query(JobAttempt).count() == 0


def test_global_lock_blocks_second_connection(database):
    with database.kw["bind"].engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CLAIM_LOCK})
        assert claim_next(database, Queue(), "worker", enabled=True) == "busy"


def test_lease_fences_replay_and_recovers_partial_batch(database):
    client = Queue()
    first = enqueue(database, client)
    second = enqueue(database, client)
    key = min(client.entries, key=client.entries.get)
    client.entries.pop(key)
    assert claim_next(database, client, "one", enabled=True) == "waiting_for_dispatch"
    reconcile_indexing(database, client)
    claim = claim_next(database, client, "one", enabled=True)
    assert claim.context.job_id == first
    renew(database, claim)
    assert claim_next(database, client, "two", enabled=True) == "running"
    store = DurableCheckpoints(database, claim, None)
    writer = store.started(claim.context, StageName.PREPARE)
    save(writer)
    store.completed(claim.context, StageName.PREPARE, None)
    writer = store.started(claim.context, StageName.PERCEPTION)
    save(writer, total=2)
    expire(database)
    with pytest.raises(LostClaim):
        save(writer, 1, 2)
    assert claim_next(database, client, "two", enabled=True) == "recovering"
    reconcile_indexing(database, client)
    new = claim_next(database, client, "two", enabled=True)
    assert new.context.job_id == first and new.attempt == 2
    with pytest.raises(LostClaim):
        renew(database, claim)
    store = DurableCheckpoints(database, new, None)
    assert store.is_complete(new.context, StageName.PREPARE)
    writer = store.started(new.context, StageName.PERCEPTION)
    assert writer.checkpoint.batch_index == 0
    save(writer, total=2, persist=lambda _: pytest.fail("replayed output"))
    with pytest.raises(ValueError):
        save(writer, 2, 3)
    save(writer, 1, 2)
    store.completed(new.context, StageName.PERCEPTION, None)
    with database() as session:
        assert session.get(IndexingJob, second).status == "queued"
        assert session.get(JobStage, (first, "perception")).processed_units == 2


def test_expired_attempts_are_bounded(database):
    client = Queue()
    job_id = enqueue(database, client)
    for number in range(1, 4):
        assert claim_next(database, client, "one", enabled=True).attempt == number
        expire(database)
        assert claim_next(database, client, "two", enabled=True) == "recovering"
        reconcile_indexing(database, client)
    assert claim_next(database, client, "two", enabled=True) == "idle"
    with database() as session:
        assert session.get(IndexingJob, job_id).status == "failed"
        assert session.query(JobAttempt).filter_by(status="failed").count() == 3


def test_deletion_invalidates_attempt_and_output_writes(database):
    client = Queue()
    job_id = enqueue(database, client)
    claim = claim_next(database, client, "one", enabled=True)
    writer = DurableCheckpoints(database, claim, None).started(claim.context, StageName.PREPARE)
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id, with_for_update=True)
        mark_for_deletion(session, video, actor_id=None)
    with pytest.raises(LostClaim):
        save(writer)
    with database() as session:
        assert session.get(JobStage, (job_id, "prepare")).status == "failed"
        assert session.scalar(select(JobAttempt)).status == "failed"


@pytest.mark.parametrize(
    "mode", ["ok", "invalid", "wrong_revision", "publish_failed", "incomplete", "error"]
)
@pytest.mark.parametrize("claim_bound", [False, True])
def test_fixture_pipeline_requires_complete_batches_validation_and_publication(
    database, mode, claim_bound
):
    client = Queue()
    job_id = enqueue(database, client)
    calls = []

    def handler(stage):
        def run(ctx, writer):
            calls.append(stage)
            if mode == "incomplete":
                save(writer, total=2)
                return None
            if mode == "error":

                def reject(session):
                    session.get(Video, ctx.video_id).title = "uncommitted"
                    session.flush()
                    raise RuntimeError("private credentials")

                save(writer, persist=reject)
            save(writer)
            if stage == StageName.FINALIZE:
                data = fixture("validation")
                data.update(
                    video_id=ctx.video_id,
                    index_revision_id=(
                        uuid4() if mode == "wrong_revision" else ctx.index_revision_id
                    ),
                )
                if mode != "invalid":
                    data["checks"]["lexical_index_complete"] = True
                    data.update(valid=True, errors=[])
                return IndexValidationResult.model_validate(data)

        return run

    def publish(session, ctx, result):
        assert mode in ("ok", "publish_failed")
        calls.append("publish")
        return mode == "ok"

    stages = tuple(Stage(stage, handler(stage)) for stage in StageName)
    bound = []

    def publisher_factory(claim):
        bound.append(claim)

        def publish_owned(session, context, result):
            assert context == claim.context
            return publish(session, context, result)

        return publish_owned

    outcome = consume_once(
        database,
        client,
        "worker",
        stages=stages,
        publish=None if claim_bound else publish,
        publisher_factory=publisher_factory if claim_bound else None,
    )
    assert len(bound) == int(claim_bound)
    if bound:
        assert bound[0].context.job_id == job_id
    assert outcome == ("idle" if mode == "ok" else "interrupted")
    assert calls == (
        [StageName.PREPARE]
        if mode in ("error", "incomplete")
        else list(StageName) + (["publish"] if mode in ("ok", "publish_failed") else [])
    )
    with database() as session:
        job = session.get(IndexingJob, job_id)
        assert job.status == ("succeeded" if mode == "ok" else "failed")
        assert session.scalar(select(JobAttempt)).status == job.status
        assert not client.entries
        assert "private" not in (job.last_error or "")
        if mode == "error":
            assert session.get(Video, job.video_id).title == "Test"
            assert session.get(JobStage, (job_id, "prepare")).checkpoint is None


def test_real_redis_consumer_and_api_presence(database, monkeypatch):
    url = os.environ.get("RECALLCAM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Requires disposable Redis.")
    key = f"test:{uuid4()}"
    for module in ("indexing_service", "indexing_outbox", "claims"):
        monkeypatch.setattr(f"recallcam_worker.{module}.INDEXING_QUEUE", key)
    for module in ("recallcam_worker.indexing_service", "recallcam_backend.routes.jobs"):
        monkeypatch.setattr(f"{module}.INDEXING_HEARTBEAT_KEY", key + ":presence")
    settings = Settings(_env_file=None, redis_url=SecretStr(url))
    with Redis.from_url(url) as client:
        try:
            assert read_consumer(settings) == "offline"
            enqueue(database, client)
            consume_once(database, client, "worker")
            assert read_consumer(settings) == "waiting_for_stages"
            assert client.ttl(key + ":presence") > 0
            assert isinstance(claim_next(database, client, "worker", enabled=True), Claim)
            client.set(key + ":presence", "unexpected")
            assert read_consumer(settings) == "unknown"
        finally:
            client.delete(key, key + ":presence")


def test_wrong_camera_cannot_start_a_job(database):
    client = Queue()
    job_id = enqueue(database, client)
    with database.begin() as session:
        job = session.get(IndexingJob, job_id)
        job.config_snapshot = {
            **job.config_snapshot,
            "camera_configuration": fixture("camera_configuration"),
        }
    assert claim_next(database, client, "one", enabled=True) == "invalid_inputs"
    with database() as session:
        assert session.get(IndexingJob, job_id).status == "failed"
        assert session.query(JobAttempt).count() == 0


def test_completed_stage_from_another_revision_cannot_be_skipped(database):
    client = Queue()
    job_id = enqueue(database, client)
    claim = claim_next(database, client, "one", enabled=True)
    store = DurableCheckpoints(database, claim, None)
    save(store.started(claim.context, StageName.PREPARE))
    store.completed(claim.context, StageName.PREPARE, None)
    with database.begin() as session:
        row = session.get(JobStage, (job_id, "prepare"))
        row.checkpoint = {**row.checkpoint, "index_revision_id": str(uuid4())}
    with pytest.raises(ValueError, match="another execution"):
        store.is_complete(claim.context, StageName.PREPARE)
