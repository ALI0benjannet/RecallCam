"""Scene configuration uses synthetic recordings and a scripted VLM only."""

from pathlib import Path
from uuid import uuid4

import pytest
import test_camera_configuration_api as geometry
from fastapi import HTTPException
from pydantic import ValidationError

from recallcam_backend.routes import cameras
from recallcam_backend.services import indexing_jobs
from recallcam_backend.services import scene_references as scenes
from recallcam_shared.contracts.access import Permission
from recallcam_shared.database.models import Artifact, Camera, CameraSceneReference, Video
from recallcam_shared.inference.vlm import VLMError, VLMErrorCode, VLMReply
from recallcam_shared.settings import Settings

recording = geometry.recording


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        vlm_model_id="synthetic",
        vlm_model_version="test",
        vlm_base_url="http://127.0.0.1:1234",
        jwt_signing_key="x" * 32,
    )


@pytest.fixture
def source(database, recording):
    with database.begin() as session:
        session.add(
            Artifact(
                video_id=recording.video.video_id,
                kind="thumbnail",
                bucket="test",
                object_key="thumbnail.jpg",
                content_type="image/jpeg",
                byte_size=10,
            )
        )
    return scenes.SceneSource(reference_video_id=recording.video.video_id)


def test_scene_permissions():
    permissions = {
        method: route.endpoint.__recallcam_permission__
        for route in cameras.router.routes
        if "scene-reference" in route.path
        for method in route.methods
    }
    assert permissions == {
        "GET": Permission.FOOTAGE_READ,
        "POST": Permission.CAMERAS_MANAGE,
        "PUT": Permission.CAMERAS_MANAGE,
        "DELETE": Permission.CAMERAS_MANAGE,
    }


@pytest.mark.parametrize("description", ["", "   ", "a" * 2001])
def test_invalid_scene(description):
    with pytest.raises(ValidationError):
        scenes.SceneSave(reference_video_id=uuid4(), base_version=0, description=description)


@pytest.mark.parametrize("case", ["absent", "uploading", "foreign", "missing_preview"])
def test_recording_gate(database, recording, source, settings, case, monkeypatch):
    monkeypatch.setattr(scenes, "sample_images", lambda *_: pytest.fail("unexpected frame access"))
    with database() as session:
        if case == "absent":
            source.reference_video_id = uuid4()
        if case == "uploading":
            session.get(Video, source.reference_video_id).upload_state = "pending"
        if case == "missing_preview":
            session.query(Artifact).filter_by(video_id=source.reference_video_id).delete()
        camera_id = recording.camera_id
        if case == "foreign":
            other = Camera(name="Other", timezone="UTC")
            session.add(other)
            session.flush()
            camera_id = other.camera_id
        with pytest.raises(HTTPException) as generation:
            scenes.generate(session, camera_id, source, settings)
        assert generation.value.status_code == 422
        save = scenes.SceneSave(**source.model_dump(), description="Door", base_version=0)
        with pytest.raises(HTTPException) as saving:
            scenes.change_scene(session, camera_id, recording.principal, settings, 0, save)
        assert saving.value.status_code == 422


def test_manual_scene_processing_and_clear(database, recording, source, settings, monkeypatch):
    monkeypatch.setattr(indexing_jobs, "validate_source", lambda *_: None)
    with database() as session:
        args = (session, recording.camera_id, recording.principal, settings)
        save = scenes.SceneSave(**source.model_dump(), description="  Side gate  ", base_version=0)
        saved = scenes.change_scene(*args, 0, save)
        assert saved.description == "Side gate" and saved.method == "manual"
        assert saved.updated_by == recording.principal.user_id
        job = indexing_jobs.request_processing(
            session, source.reference_video_id, recording.principal, settings
        )
        assert job.config_snapshot["scene_reference"] == {"version": 1, "description": "Side gate"}
        with pytest.raises(HTTPException) as stale:
            scenes.change_scene(*args, 0, save)
        assert stale.value.status_code == 409
        update = save.model_copy(update={"description": "Door at right", "base_version": 1})
        assert scenes.change_scene(*args, 1, update).version == 2
        cleared = scenes.change_scene(*args, 2, None)
        assert cleared.version == 3 and cleared.description is None
        session.refresh(job)
        assert job.config_snapshot["scene_reference"]["description"] == "Side gate"


def fake_frames(monkeypatch):
    paths = []

    def download(self, bucket, key, path, max_bytes):
        path.write_bytes(b"synthetic")

    def thumbnail(source, target, settings, *, offset_seconds=None):
        paths.append((target, offset_seconds))
        target.write_bytes(b"\xff\xd8\xffsynthetic")
        return True

    monkeypatch.setattr(scenes.S3Storage, "download", download)
    monkeypatch.setattr(scenes, "create_thumbnail", thumbnail)
    return paths


def test_generate_review_and_edit(database, recording, settings, source, monkeypatch):
    paths = fake_frames(monkeypatch)

    def describe(self, *, system, prompt, images):
        assert len(images) == 3
        assert "English" in system
        return VLMReply('{"description":"A door on the left."}', self.model, 1)

    monkeypatch.setattr(scenes.HttpVLMClient, "describe", describe)
    with database() as session:
        draft = scenes.generate(session, recording.camera_id, source, settings)
        assert draft.description == "A door on the left."
        assert session.get(CameraSceneReference, recording.camera_id) is None
        assert len({offset for _, offset in paths}) == 3
        assert all(not path.parent.exists() for path, _ in paths)
        save = scenes.SceneSave(
            **source.model_dump(), description="Left door.", base_version=0, draft=draft
        )
        saved = scenes.change_scene(
            session, recording.camera_id, recording.principal, settings, 0, save
        )
        assert saved.method == "ai_assisted" and saved.prompt_version == "scene_reference.v3"
        assert saved.model_id == "synthetic" and saved.description == "Left door."


@pytest.mark.parametrize(
    "reply_text",
    [
        '```json\n{"description":"A door on the left."}\n```',
        '```\n{"description":"A door on the left."}\n```',
    ],
)
def test_generate_accepts_fenced_json(
    database, recording, settings, source, monkeypatch, reply_text
):
    fake_frames(monkeypatch)
    monkeypatch.setattr(
        scenes.HttpVLMClient,
        "describe",
        lambda self, **kwargs: VLMReply(reply_text, self.model, 1),
    )
    with database() as session:
        draft = scenes.generate(session, recording.camera_id, source, settings)
        assert draft.description == "A door on the left."


@pytest.mark.parametrize("status", [502, 504])
def test_failed_generation_preserves_text(
    database, recording, settings, source, monkeypatch, status
):
    paths = fake_frames(monkeypatch)

    def describe(self, **kwargs):
        if status == 504:
            raise VLMError(VLMErrorCode.TIMEOUT, "timeout")
        return VLMReply("malformed", self.model, 1)

    monkeypatch.setattr(scenes.HttpVLMClient, "describe", describe)
    with database() as session:
        save = scenes.SceneSave(**source.model_dump(), description="Entrance", base_version=0)
        scenes.change_scene(session, recording.camera_id, recording.principal, settings, 0, save)
        with pytest.raises(HTTPException) as failure:
            scenes.generate(session, recording.camera_id, source, settings)
        assert failure.value.status_code == status
        assert paths and all(not Path(path).exists() for path, _ in paths)
        assert session.get(CameraSceneReference, recording.camera_id).description == "Entrance"


def test_unapproved_provider_never_reads_frames(database, recording, settings, source, monkeypatch):
    monkeypatch.setattr(scenes, "sample_images", lambda *_: pytest.fail("read private footage"))
    external = settings.model_copy(update={"vlm_base_url": "https://synthetic.example.test"})
    with database() as session, pytest.raises(HTTPException) as error:
        scenes.generate(session, recording.camera_id, source, external)
    assert error.value.status_code == 403


def test_removed_source_during_sampling_stops_generation(
    database, recording, settings, source, monkeypatch
):
    with database() as session:

        def remove(video, _settings):
            video.upload_state = "deleting"
            session.commit()
            return [scenes.VLMImage(b"synthetic")]

        monkeypatch.setattr(scenes, "sample_images", remove)
        monkeypatch.setattr(
            scenes.HttpVLMClient, "describe", lambda *a, **kw: pytest.fail("sent frames")
        )
        with pytest.raises(HTTPException) as error:
            scenes.generate(session, recording.camera_id, source, settings)
        assert error.value.status_code == 422
