"""P07 versioning, permissions and P02 snapshot capture against a disposable PostgreSQL DB."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from recallcam_backend.routes import cameras
from recallcam_backend.services import indexing_jobs
from recallcam_backend.services.camera_configurations import (
    create_configuration,
    latest_configuration,
    read_configuration,
)
from recallcam_shared.contracts.access import Permission, Role
from recallcam_shared.contracts.camera_configuration import (
    CameraConfigurationCreate,
    reference_frame_id,
)
from recallcam_shared.contracts.perception import CameraConfiguration as CameraConfigurationRecord
from recallcam_shared.database.models import AuditEvent, Camera, User, Video
from recallcam_shared.settings import Settings

LINE = {
    "line_id": "99999999-9999-4999-8999-999999999992",
    "name": "Door",
    "start": {"x": 0.1, "y": 0.5},
    "end": {"x": 0.9, "y": 0.5},
    "entry_direction": "negative_to_positive",
}


def body(video_id, base_version=0, **overrides):
    values = {"base_version": base_version, "reference_video_id": video_id, "lines": [LINE]}
    return CameraConfigurationCreate(**{**values, **overrides})


@pytest.fixture
def recording(database):
    """A ready recording, its camera and an administrator, rolled back after the test."""
    with database() as session:
        camera = Camera(name="Entrance", timezone="UTC")
        admin = User(
            email=f"p07-{uuid4()}@example.test",
            display_name="P07 Admin",
            password_hash="unused",
            role="administrator",
        )
        session.add_all([camera, admin])
        session.flush()
        start = datetime.now(UTC)
        video = Video(
            camera_id=camera.camera_id,
            title="Entrance sample",
            original_filename="entrance.mp4",
            content_type="video/mp4",
            expected_byte_size=100,
            byte_size=100,
            sha256="b" * 64,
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
        session.commit()
        principal = SimpleNamespace(user_id=admin.user_id, role=Role.ADMINISTRATOR)
        return SimpleNamespace(video=video, camera_id=camera.camera_id, principal=principal)


def test_routes_use_read_and_manage_permissions():
    permissions = {
        (route.path, method): route.endpoint.__recallcam_permission__
        for route in cameras.router.routes
        if "configuration" in route.path
        for method in route.methods
    }
    assert permissions == {
        ("/cameras/{camera_id}/configuration", "GET"): Permission.FOOTAGE_READ,
        ("/cameras/{camera_id}/configurations", "GET"): Permission.FOOTAGE_READ,
        ("/cameras/{camera_id}/configurations", "POST"): Permission.CAMERAS_MANAGE,
    }


def test_versions_append_and_reject_stale_or_foreign_inputs(database, recording):
    with database() as session:
        first = create_configuration(
            session, recording.camera_id, body(recording.video.video_id), recording.principal
        )
        assert first.version == 1
        assert first.reference_frame_id == reference_frame_id(recording.video.video_id)
        assert (first.reference_width, first.reference_height) == (640, 480)

        with pytest.raises(HTTPException) as stale:
            create_configuration(
                session, recording.camera_id, body(recording.video.video_id), recording.principal
            )
        assert stale.value.status_code == 409

        second = create_configuration(
            session,
            recording.camera_id,
            body(recording.video.video_id, base_version=1, note="Moved door"),
            recording.principal,
        )
        assert second.version == 2
        assert latest_configuration(session, recording.camera_id).version == 2

        view = read_configuration(session, second)
        assert view.created_by_name == "P07 Admin"
        assert view.note == "Moved door"
        assert view.configuration.lines[0].entry_direction == "negative_to_positive"

        other = Camera(name="Other", timezone="UTC")
        session.add(other)
        session.flush()
        with pytest.raises(HTTPException) as foreign:
            create_configuration(
                session, other.camera_id, body(recording.video.video_id), recording.principal
            )
        assert foreign.value.status_code == 422

        audited = session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.action == "camera.configuration_created",
                AuditEvent.resource_id == str(recording.camera_id),
            )
        )
        assert audited == 2


def test_archived_camera_cannot_change(database, recording):
    with database() as session:
        session.get(Camera, recording.camera_id).is_active = False
        session.commit()
        with pytest.raises(HTTPException) as archived:
            create_configuration(
                session, recording.camera_id, body(recording.video.video_id), recording.principal
            )
        assert archived.value.status_code == 409


def test_process_request_snapshots_latest_configuration(database, recording, monkeypatch):
    monkeypatch.setattr(indexing_jobs, "validate_source", lambda *_: None)
    with database() as session:
        saved = create_configuration(
            session, recording.camera_id, body(recording.video.video_id), recording.principal
        )
        job = indexing_jobs.request_processing(
            session, recording.video.video_id, recording.principal, Settings(_env_file=None)
        )
        captured = CameraConfigurationRecord.model_validate(
            job.config_snapshot["camera_configuration"]
        )
        assert captured.configuration_id == saved.configuration_id
        assert captured.version == 1
        assert "camera configuration revision" not in job.config_snapshot["pending"]

        # A later edit must not change the queued job's lines and zones.
        create_configuration(
            session,
            recording.camera_id,
            body(recording.video.video_id, base_version=1, lines=[]),
            recording.principal,
        )
        session.refresh(job)
        assert job.config_snapshot["camera_configuration"]["version"] == 1
