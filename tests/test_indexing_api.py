"""P02 request boundaries with labelled in-memory database/storage doubles."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from recallcam_backend.routes.jobs import router
from recallcam_backend.services import indexing_jobs as service
from recallcam_shared.contracts.access import Permission
from recallcam_shared.contracts.jobs import QueueMessage, StageName
from recallcam_shared.database.models import IndexingJob, IndexRevision, JobStage, OutboxEvent
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable


def test_configuration_snapshot_contains_no_credentials_and_changes_with_models():
    settings = Settings(_env_file=None, vlm_api_key=SecretStr("private-key"))
    revision, snapshot = service.configuration_snapshot(settings)
    assert "private-key" not in repr(snapshot)
    assert not snapshot["execution_ready"]
    assert snapshot["processing_config"] is None
    assert "profile_missing" in snapshot["pending"]
    assert service.configuration_snapshot(settings) == (revision, snapshot)
    changed = settings.model_copy(update={"vlm_model_id": "another-model"})
    assert service.configuration_snapshot(changed)[0] != revision


def test_all_processing_routes_require_job_management_permission():
    assert len(router.routes) == 5
    assert all(
        route.endpoint.__recallcam_permission__ == Permission.JOBS_MANAGE for route in router.routes
    )


def test_duplicate_process_returns_original_without_storage_or_new_writes(monkeypatch):
    existing = IndexingJob(job_id=uuid4(), status="queued")
    session = Mock()
    monkeypatch.setattr(service, "visible_video", Mock())
    monkeypatch.setattr(service, "active_job", lambda *_: existing)
    storage_check = Mock()
    monkeypatch.setattr(service, "validate_source", storage_check)
    assert service.request_processing(session, uuid4(), Mock(), Mock()) is existing
    session.add.assert_not_called()
    session.commit.assert_not_called()
    storage_check.assert_not_called()


def test_process_creates_job_seven_stages_and_small_outbox_atomically(monkeypatch):
    objects = []
    session = Mock()
    session.add.side_effect = objects.append

    def assign_job_id():
        for obj in objects:
            if isinstance(obj, IndexingJob):
                obj.job_id = obj.job_id or uuid4()

    session.flush.side_effect = assign_job_id
    source = SimpleNamespace(sha256="a" * 64, camera_id=uuid4())
    monkeypatch.setattr(service, "visible_video", lambda *_args, **_kwargs: source)
    monkeypatch.setattr(service, "active_job", lambda *_: None)
    monkeypatch.setattr(service, "validate_source", Mock())
    staged = Mock()
    monkeypatch.setattr(service, "stage_revision", staged)
    session.get.return_value = None  # No saved scene reference.
    monkeypatch.setattr(service, "latest_configuration", lambda *_: None)
    actor = SimpleNamespace(user_id=uuid4())
    job = service.request_processing(session, uuid4(), actor, Settings(_env_file=None))
    assert isinstance(job, IndexingJob)
    stages = [obj for obj in objects if isinstance(obj, JobStage)]
    assert [item.stage for item in stages] == list(StageName)
    assert [item.position for item in stages] == list(range(7))
    outbox = next(obj for obj in objects if isinstance(obj, OutboxEvent))
    assert QueueMessage.model_validate(outbox.payload).job_id == job.job_id
    assert set(outbox.payload) == {"schema_version", "producer_version", "job_id"}
    staged.assert_called_once_with(session, job, source)
    session.commit.assert_called_once()


def test_incomplete_recording_cannot_enqueue():
    with pytest.raises(HTTPException) as error:
        service.validate_source(SimpleNamespace(upload_state="uploading"), Mock())
    assert error.value.status_code == 409


def test_retry_of_completed_job_rejected_and_history_untouched(monkeypatch):
    job = SimpleNamespace(video_id=uuid4(), status="succeeded")
    session = Mock()
    session.get.return_value = job
    session.scalar.return_value = job
    monkeypatch.setattr(
        service, "visible_video", lambda *_args, **_kwargs: SimpleNamespace(video_id=job.video_id)
    )
    monkeypatch.setattr(service, "active_job", lambda *_: None)
    with pytest.raises(HTTPException) as error:
        service.retry_processing(session, uuid4(), Mock(), Mock())
    assert error.value.status_code == 409
    session.commit.assert_not_called()


def test_head_checks_size_and_hides_storage_sdk_errors():
    storage = object.__new__(S3Storage)
    storage.client = Mock()
    storage.client.head_object.return_value = {"ContentLength": 20}
    storage.check_original("bucket", "videos/source", 20)
    with pytest.raises(StorageUnavailable, match="size has changed"):
        storage.check_original("bucket", "videos/source", 21)


def test_postgres_http_enqueue_permissions_and_retry(monkeypatch):
    """Opt-in disposable DB only, rollback contains all synthetic rows."""
    import asyncio
    import os
    from datetime import UTC, datetime, timedelta

    import httpx
    from sqlalchemy import func, select

    from recallcam_backend.main import create_app
    from recallcam_backend.security import TokenService
    from recallcam_shared.database.connection import create_database_engine
    from recallcam_shared.database.models import Camera, User, Video

    url = os.environ.get("RECALLCAM_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RECALLCAM_TEST_DATABASE_URL must name a disposable migrated PostgreSQL DB")
    settings = Settings(
        _env_file=None,
        database_url=SecretStr(url),
        jwt_signing_key=SecretStr("test-only-signing-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(
        "recallcam_backend.routes.jobs.read_consumer", lambda _: "waiting_for_stages"
    )
    engine = create_database_engine(settings)
    with engine.connect() as connection:
        transaction = connection.begin()
        # API commits release their savepoints, preserving the outer rollback.
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            with factory() as session:
                admin = User(
                    email=f"admin-{uuid4()}@test.invalid",
                    display_name="Synthetic admin",
                    password_hash="fixture",
                    role="administrator",
                )
                operator = User(
                    email=f"operator-{uuid4()}@test.invalid",
                    display_name="Synthetic operator",
                    password_hash="fixture",
                    role="operator",
                )
                camera = Camera(name="Synthetic doorway", timezone="UTC")
                session.add_all([admin, operator, camera])
                session.flush()
                start = datetime.now(UTC)
                video = Video(
                    camera_id=camera.camera_id,
                    uploaded_by=admin.user_id,
                    title="Synthetic recording",
                    original_filename="fixture.mp4",
                    content_type="video/mp4",
                    expected_byte_size=20,
                    byte_size=20,
                    sha256="a" * 64,
                    source_bucket="fixtures",
                    object_key=f"synthetic/{uuid4()}/source.mp4",
                    upload_state="ready",
                    metadata_state="ready",
                    thumbnail_state="failed",
                    recording_start=start,
                    recording_end=start + timedelta(seconds=20),
                    recording_timezone="UTC",
                    duration_seconds=20,
                    width=854,
                    height=480,
                    frame_rate=25,
                )
                session.add(video)
                session.commit()
                video_id = video.video_id
                token_service = TokenService(settings)
                admin_token = token_service.create(admin)[0]
                operator_token = token_service.create(operator)[0]
            monkeypatch.setattr(S3Storage, "check_original", lambda *_: None)
            monkeypatch.setattr(S3Storage, "__init__", lambda *_: None)
            app = create_app(settings)
            app.state.session_factory = factory
            app.state.tokens = token_service

            async def exercise():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    path = f"/api/videos/{video_id}/process"
                    assert (await client.post(path)).status_code == 401
                    denied = {"Authorization": f"Bearer {operator_token}"}
                    assert (await client.post(path, headers=denied)).status_code == 403
                    headers = {"Authorization": f"Bearer {admin_token}"}
                    first = await client.post(path, headers=headers)
                    assert first.status_code == 202, first.text
                    body = first.json()
                    assert body["status"] == "pending_publication"
                    assert body["position"] == 1
                    assert body["attempts"] == 0 and body["current_stage"] is None
                    second = await client.post(path, headers=headers)
                    assert second.json()["job_id"] == body["job_id"]
                    assert (await client.get("/api/jobs", headers=denied)).status_code == 403
                    page = await client.get("/api/jobs", headers=headers)
                    assert page.json()["consumer"] == "waiting_for_stages"
                    assert any(row["job_id"] == body["job_id"] for row in page.json()["items"])
                    detail = await client.get(f"/api/jobs/{body['job_id']}", headers=headers)
                    assert detail.json()["video"]["indexing_status"] == "pending_publication"
                    with factory() as session:
                        job = session.get(IndexingJob, body["job_id"])
                        assert session.get(IndexRevision, job.index_revision_id).state == "staged"
                        original_order = job.enqueue_order
                        assert (
                            session.scalar(
                                select(func.count())
                                .select_from(JobStage)
                                .where(JobStage.job_id == job.job_id)
                            )
                            == 7
                        )
                        assert (
                            session.scalar(
                                select(func.count())
                                .select_from(OutboxEvent)
                                .where(OutboxEvent.job_id == job.job_id)
                            )
                            == 1
                        )
                        job.status = "failed"
                        job.last_error = "Synthetic failure"
                        session.commit()
                    retried = await client.post(
                        f"/api/jobs/{body['job_id']}/retry", headers=headers
                    )
                    assert retried.status_code == 202, retried.text
                    assert retried.json()["job_id"] == body["job_id"]
                    assert retried.json()["status"] == "pending_publication"
                    with factory() as session:
                        job = session.get(IndexingJob, body["job_id"])
                        assert job.enqueue_order > original_order
                        job.status = "running"
                        job.current_stage = "prepare"
                        stage = session.get(JobStage, (job.job_id, "prepare"))
                        stage.status = "running"
                        stage.processed_units, stage.total_units, stage.unit = 7, 10, "chunks"
                        session.commit()
                    page = await client.get("/api/jobs?status=running", headers=headers)
                    running = page.json()["items"][0]
                    assert running["position"] is None and running["current_stage"] == "prepare"
                    assert running["processed_units"] == 7 and running["total_units"] == 10
                    assert running["unit"] == "chunks"

            asyncio.run(exercise())
        finally:
            transaction.rollback()
    engine.dispose()
