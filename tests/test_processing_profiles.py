"""P03 versioned snapshots; synthetic models, no inference or provider requests."""

import json
from pathlib import Path

import pytest
import test_camera_configuration_api as camera_api
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select
from test_camera_configuration_api import body
from test_indexing_worker import Queue, enqueue, fixture

from recallcam_backend.services import indexing_jobs as jobs
from recallcam_backend.services.camera_configurations import create_configuration, to_record
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.database.models import AuditEvent, IndexingJob, IndexRevision, JobStage, Video
from recallcam_shared.processing_profiles import (
    MAX_PROFILE_BYTES,
    ProcessingProfileError,
    SceneContext,
    capture_configuration,
    configuration_summary,
    load_profile,
    validate_configuration,
)
from recallcam_shared.settings import Settings
from recallcam_worker.claims import claim_next

recording = camera_api.recording


def inputs():
    profile = ProcessingConfig.model_validate(fixture("config"))
    camera = CameraConfiguration.model_validate(fixture("camera_configuration"))
    settings = Settings(
        _env_file=None,
        vlm_model_id=profile.vlm_model.model_id,
        llm_model_id=profile.llm_model.model_id,
    )
    return settings, camera, profile


def test_snapshot_roundtrip_provenance_secrets_and_runtime_binding():
    settings, camera, profile = inputs()
    settings = settings.model_copy(
        update={
            "vlm_api_key": SecretStr("private-secret"),
            "vlm_base_url": "http://private-provider.test:1234",
        }
    )
    revision, document = capture_configuration(settings, camera, profile)
    captured = validate_configuration(document, revision)
    assert captured.execution_ready and captured.profile_revision == profile.config_revision
    assert captured.processing_config.config_revision == revision
    assert capture_configuration(settings, camera, profile) == (revision, document)
    assert document["camera_configuration"] == camera.model_dump(mode="json")
    assert "private-secret" not in repr(document) and "private-provider" not in repr(document)
    # Processing limits/IDs are fixed; provider location and credentials may rotate.
    rotated = settings.model_copy(
        update={
            "vlm_max_frames": 1,
            "vlm_model_id": "new-model",
            "vlm_base_url": "http://rotated.test:1234",
        }
    )
    effective = captured.runtime.bind(rotated, captured.processing_config)
    assert effective.vlm_max_frames == settings.vlm_max_frames
    assert effective.vlm_model_id == profile.vlm_model.model_id
    assert effective.vlm_base_url == rotated.vlm_base_url
    assert effective.vlm_api_key.get_secret_value() == "private-secret"


def test_http_models_are_resolved_from_environment_before_capture():
    settings, camera, profile = inputs()
    document = profile.model_dump(mode="json")
    for role in ("vlm", "llm"):
        document[role + "_model"].update(
            model_id="env:" + role.upper() + "_MODEL_ID",
            model_version="env:" + role.upper() + "_MODEL_VERSION",
        )
    template = ProcessingConfig.model_validate(document)
    settings = settings.model_copy(
        update={"vlm_model_version": "vision-v1", "llm_model_version": "text-v1"}
    )
    revision, captured = capture_configuration(settings, camera, template)
    snapshot = validate_configuration(captured, revision)
    assert snapshot.execution_ready
    assert snapshot.processing_config.vlm_model.model_id == settings.vlm_model_id
    assert snapshot.processing_config.vlm_model.model_version == "vision-v1"
    assert snapshot.processing_config.llm_model.model_version == "text-v1"
    assert template.vlm_model.model_id == "env:VLM_MODEL_ID"
    changed, _ = capture_configuration(
        settings.model_copy(update={"vlm_model_version": "vision-v2"}), camera, template
    )
    assert changed != revision
    assert (
        validate_configuration(captured, revision).processing_config.vlm_model.model_version
        == "vision-v1"
    )
    _, incomplete = capture_configuration(
        settings.model_copy(update={"vlm_model_version": ""}), camera, template
    )
    assert not incomplete["execution_ready"] and "placeholders" in incomplete["pending"]


@pytest.mark.parametrize("field", ["batch_size", "selection_policy_version", "vlm_model"])
def test_processing_changes_get_new_revisions(field):
    settings, camera, profile = inputs()
    changed = profile.model_dump(mode="json")
    changed[field] = {
        "batch_size": 2,
        "selection_policy_version": "selection/new",
        "vlm_model": dict(changed["vlm_model"], prompt_version="caption/new"),
    }[field]
    assert (
        capture_configuration(settings, camera, ProcessingConfig.model_validate(changed))[0]
        != capture_configuration(settings, camera, profile)[0]
    )


def test_camera_and_runtime_changes_get_new_revisions():
    settings, camera, profile = inputs()
    baseline, _ = capture_configuration(settings, camera, profile)
    assert (
        capture_configuration(settings.model_copy(update={"vlm_max_frames": 1}), camera, profile)[0]
        != baseline
    )
    assert (
        capture_configuration(
            settings, camera.model_copy(update={"version": camera.version + 1}), profile
        )[0]
        != baseline
    )


@pytest.mark.parametrize("mutation", ["policy", "readiness", "camera", "revision"])
def test_snapshot_tampering_is_rejected(mutation):
    revision, document = capture_configuration(*inputs())
    if mutation == "policy":
        document["runtime"]["vlm_max_frames"] = 1
    if mutation == "readiness":
        document["execution_ready"] = False
    if mutation == "camera":
        document["camera_configuration"]["version"] += 1
    if mutation == "revision":
        document["processing_config"]["config_revision"] = "wrong"
    with pytest.raises(ValueError):
        validate_configuration(document, revision)
    assert not configuration_summary(document, revision)["configuration_ready"]


def test_missing_profile_camera_models_and_placeholders_are_visible():
    settings, camera, profile = inputs()
    revision, document = capture_configuration(
        Settings(_env_file=None, vlm_model_id="", llm_model_id=""), None, None
    )
    assert document["pending"] == [
        "profile_missing",
        "camera_missing",
        "vlm_missing",
        "llm_missing",
    ]
    assert not configuration_summary(document, revision)["configuration_ready"]
    example = load_profile(Path("configs/processing.example.json"))
    _, document = capture_configuration(settings, camera, example)
    assert "placeholders" in document["pending"]
    _, document = capture_configuration(
        settings.model_copy(update={"llm_model_id": "different"}), camera, profile
    )
    assert "llm_mismatch" in document["pending"]


@pytest.mark.parametrize(
    "body", [b'{"private":"secret"}', b'{"x":1,"x":2}', b"{", b"x" * (MAX_PROFILE_BYTES + 1)]
)
def test_invalid_profile_has_safe_error(tmp_path, body):
    path = tmp_path / "private-endpoint-secret.json"
    path.write_bytes(body)
    with pytest.raises(ProcessingProfileError) as error:
        load_profile(path)
    assert str(error.value) == "The configured processing profile is unreadable or invalid."
    with pytest.raises(HTTPException) as error:
        jobs.configuration_snapshot(Settings(_env_file=None, processing_config_path=path))
    assert error.value.status_code == 503


def test_blank_and_missing_path(tmp_path):
    assert Settings(_env_file=None, processing_config_path="").processing_config_path is None
    assert load_profile(None) is None
    with pytest.raises(ProcessingProfileError):
        load_profile(tmp_path / "missing.json")


def configured_job(database, recording, tmp_path, monkeypatch):
    settings, _, profile = inputs()
    path = tmp_path / "profile.json"
    path.write_text(profile.model_dump_json())
    settings = settings.model_copy(update={"processing_config_path": path})
    monkeypatch.setattr(jobs, "validate_source", lambda *_: None)
    with database() as session:
        configuration = create_configuration(
            session, recording.camera_id, body(recording.video.video_id), recording.principal
        )
        job = jobs.request_processing(
            session, recording.video.video_id, recording.principal, Settings(_env_file=None)
        )
        return settings, job.job_id, to_record(configuration)


def test_resolve_preserves_camera_fifo_outbox_and_updates_revision(
    database, recording, tmp_path, monkeypatch
):
    settings, job_id, camera = configured_job(database, recording, tmp_path, monkeypatch)
    with database() as session:
        before = session.get(IndexingJob, job_id)
        order, index_id = before.enqueue_order, before.index_revision_id
        create_configuration(
            session,
            recording.camera_id,
            body(recording.video.video_id, base_version=1),
            recording.principal,
        )
        resolved = jobs.resolve_configuration(session, job_id, recording.principal, settings)
        assert resolved.enqueue_order == order and resolved.index_revision_id == index_id
        assert resolved.config_snapshot["execution_ready"]
        assert resolved.config_snapshot["camera_configuration"] == camera.model_dump(mode="json")
        assert session.get(IndexRevision, index_id).config_revision == resolved.config_revision
        assert session.scalar(
            select(AuditEvent).where(AuditEvent.action == "video.processing_configuration_resolved")
        ).resource_id == str(recording.video.video_id)
        public = jobs.read_job(session, job_id, settings).model_dump(mode="json")
        assert public["configuration_ready"] and not public["configuration_pending"]
        assert "config_snapshot" not in public and "runtime" not in public
        # Already complete snapshots are not rewritten by deployment changes.
        previous = resolved.config_revision
        assert (
            jobs.resolve_configuration(
                session, job_id, recording.principal, Settings(_env_file=None)
            ).config_revision
            == previous
        )


@pytest.mark.parametrize(
    "blocked", ["checkpoint", "running", "source", "validation", "outputs", "timeline"]
)
def test_resolution_rejects_existing_work_or_changed_source(
    database, recording, tmp_path, monkeypatch, blocked
):
    settings, job_id, _ = configured_job(database, recording, tmp_path, monkeypatch)
    with database() as session:
        job = session.get(IndexingJob, job_id)
        stage = session.get(JobStage, (job_id, "prepare"))
        if blocked == "checkpoint":
            stage.checkpoint = {"saved": True}
        if blocked == "running":
            job.status = "running"
        if blocked == "source":
            session.get(Video, job.video_id).sha256 = "f" * 64
        if blocked == "timeline":
            from datetime import timedelta

            session.get(Video, job.video_id).recording_start += timedelta(seconds=1)
        if blocked == "validation":
            session.get(IndexRevision, job.index_revision_id).validation = {"valid": False}
        if blocked == "outputs":
            stage.output_references = {"object": "saved"}
        session.commit()
        previous = job.config_revision
        with pytest.raises(HTTPException) as error:
            jobs.resolve_configuration(session, job_id, recording.principal, settings)
        assert error.value.status_code == 409
        assert session.get(IndexingJob, job_id).config_revision == previous


def test_worker_validates_hash_and_legacy_requires_resolution(database):
    queue = Queue()
    job_id = enqueue(database, queue)
    with database.begin() as session:
        job = session.get(IndexingJob, job_id)
        changed = dict(job.config_snapshot)
        changed["runtime"] = dict(changed["runtime"], vlm_max_frames=1)
        job.config_snapshot = changed
    assert claim_next(database, queue, "test", enabled=True) == "invalid_inputs"


def test_legacy_ready_snapshot_needs_explicit_resolution(database):
    queue = Queue()
    job_id = enqueue(database, queue)
    with database.begin() as session:
        job = session.get(IndexingJob, job_id)
        changed = dict(job.config_snapshot)
        changed.pop("format_version")
        job.config_snapshot = changed
    assert claim_next(database, queue, "test", enabled=True) == "waiting_for_configuration"


def test_attempted_job_cannot_resolve_and_retries_keep_snapshot(database, tmp_path, monkeypatch):
    queue = Queue()
    job_id = enqueue(database, queue)
    claim = claim_next(database, queue, "test", enabled=True)
    monkeypatch.setattr(jobs, "validate_source", lambda *_: None)
    # The test's administrator scope is explicit; no user is needed for nullable audit actor.
    from types import SimpleNamespace

    from recallcam_shared.contracts.access import Role

    principal = SimpleNamespace(user_id=None, role=Role.ADMINISTRATOR)
    with database() as session:
        job = session.get(IndexingJob, job_id)
        original = json.dumps(job.config_snapshot, sort_keys=True)
        job.status = "failed"
        session.commit()
        jobs.retry_processing(session, job_id, principal, Settings(_env_file=None))
        assert json.dumps(job.config_snapshot, sort_keys=True) == original
        with pytest.raises(HTTPException) as error:
            jobs.resolve_configuration(session, job_id, principal, Settings(_env_file=None))
        assert error.value.status_code == 409
        assert (
            claim.runtime.bind(Settings(_env_file=None), claim.settings).vlm_model_id
            == "synthetic-vlm"
        )


def test_scene_snapshot_is_immutable_and_absent_from_legacy_revisions():
    settings, camera, profile = inputs()
    revision, original = capture_configuration(settings, camera, profile)
    assert "scene_reference" not in original
    assert validate_configuration(original, revision).scene_reference is None
    first = SceneContext(version=1, description="Door beside the counter.")
    captured_revision, captured = capture_configuration(settings, camera, profile, first)
    assert captured_revision != revision
    assert captured["processing_config"]["vlm_model"]["prompt_version"] == "caption.v5"
    second = SceneContext(version=2, description="Door behind a desk.")
    assert capture_configuration(settings, camera, profile, second)[0] != captured_revision
    assert validate_configuration(captured, captured_revision).scene_reference == first
    assert capture_configuration(settings, camera, profile) == (revision, original)
    captured["scene_reference"]["description"] = "Changed after capture"
    with pytest.raises(ValueError):
        validate_configuration(captured, captured_revision)
