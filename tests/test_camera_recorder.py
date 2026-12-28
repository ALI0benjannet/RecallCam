"""P16 closed-segment storage on a disposable database. No publish or indexing side effects."""

import shutil
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from recallcam_backend.routes import cameras
from recallcam_backend.services import camera_streams, videos
from recallcam_backend.services.camera_archive import camera_days
from recallcam_shared.contracts.access import Permission, Role
from recallcam_shared.database.models import Camera, IndexingJob, User, Video
from recallcam_shared.settings import Settings
from recallcam_worker import camera_recorder as recorder


@pytest.fixture
def owner(database):
    with database() as session:
        user = User(
            email=f"{uuid4()}@example.test",
            display_name="Test Publisher",
            password_hash="disabled",
            role=Role.ADMINISTRATOR.value,
        )
        camera = Camera(name=f"RTSP-{uuid4()}", timezone="Africa/Tunis")
        session.add_all([camera, user])
        session.commit()
        return camera_streams.StreamOwner(
            user_id=user.user_id,
            auth_version=user.auth_version,
            camera_id=camera.camera_id,
            timezone=camera.timezone,
        )


def test_publish_route_is_admin_only():
    assert cameras.publish_camera.__recallcam_permission__ == Permission.VIDEOS_MANAGE


def test_publish_grant_is_scoped_and_single_use(tmp_path, owner, database, monkeypatch):
    settings = Settings()
    keys = {}

    @contextmanager
    def fake_keys(_):
        def put(key, value, ex):
            assert ex == 60
            keys[key] = value

        yield SimpleNamespace(set=put, getdel=lambda key: keys.pop(key, None))

    monkeypatch.setattr(camera_streams, "stream_keys", fake_keys)
    monkeypatch.setattr(recorder, "stream_keys", fake_keys)
    with database() as db:
        grant = camera_streams.issue_grant(db, settings, owner.user_id, owner.camera_id)
    assert grant["password"] not in str(keys)
    payload = dict(protocol="rtsp", action="publish", user="sim", **grant)

    def authorize(**changes):
        recorder.authorize_publish(
            recorder.MediaRequest(**(payload | changes)), settings, database, tmp_path
        )

    for invalid in (
        {"action": "read"},
        {"path": "../invalid"},
        {"path": f"sim/{uuid4().hex}"},
        {"protocol": "rtmp"},
        {"password": "0" * 48},
    ):
        with pytest.raises(HTTPException) as denied:
            authorize(**invalid)
        assert denied.value.status_code == 401
    assert not list(tmp_path.iterdir())
    authorize()
    assert not keys
    with pytest.raises(HTTPException):
        authorize()
    manifest = tmp_path / grant["path"].split("/")[1] / "owner.json"
    assert camera_streams.StreamOwner.model_validate_json(manifest.read_bytes()) == owner
    assert grant["password"] not in manifest.read_text()


def test_revoked_publisher_cannot_store_more_clips(owner, database):
    with database() as session:
        user = session.get(User, owner.user_id)
        user.auth_version += 1
        with pytest.raises(HTTPException) as revoked:
            recorder.publisher(session, owner)
        assert revoked.value.status_code == 403
        user.role = Role.OPERATOR
        with pytest.raises(HTTPException):
            camera_streams.issue_grant(session, Settings(), owner.user_id, owner.camera_id)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="Needs FFmpeg")
def test_closed_segment_recovery_is_idempotent_and_manual(tmp_path, database, owner, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    (folder / "owner.json").write_text(owner.model_dump_json())
    segment = folder / "1700000000-123456.mp4.ready"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x90:r=25",
            "-t",
            "1.6",
            "-c:v",
            "libx264",
            "-movflags",
            "+frag_keyframe+empty_moov",
            "-f",
            "mp4",
            str(segment),
        ],
        check=True,
        timeout=15,
    )
    storage = Mock()
    monkeypatch.setattr(videos, "S3Storage", lambda _: storage)
    storage.upload.side_effect = OSError("synthetic outage")
    with pytest.raises(OSError):
        recorder.ingest(segment, database, settings)
    assert segment.exists()
    storage.upload.side_effect = None
    recorder.ingest(segment, database, settings)
    storage.upload.reset_mock()
    recorder.ingest(segment, database, settings)
    storage.upload.assert_not_called()
    with database() as session:
        footage = session.scalars(select(Video).where(Video.camera_id == owner.camera_id)).all()
        assert len(footage) == 1
        clip = footage[0]
        assert clip.upload_state == "ready" and clip.recording_timezone == owner.timezone
        assert clip.recording_start == datetime.fromtimestamp(1700000000, UTC).replace(
            microsecond=123456
        )
        assert clip.duration_seconds == pytest.approx(1.6, abs=0.05)
        archive = camera_days(session, session.get(Camera, owner.camera_id).name, None, 1, 6)
        assert archive.items[0].clips[0].video_id == clip.video_id
        jittered = clip.recording_end - timedelta(milliseconds=14)
        scope = (session, owner.camera_id, recorder.UUID(hex=folder.name))
        assert recorder.segment_start(*scope, jittered) == clip.recording_end
        later = clip.recording_end + timedelta(seconds=3)
        assert recorder.segment_start(*scope, later) == later
        assert recorder.segment_start(session, owner.camera_id, uuid4(), jittered) == jittered
        assert (
            session.scalar(select(IndexingJob).where(IndexingJob.video_id == clip.video_id)) is None
        )
