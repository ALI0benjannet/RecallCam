"""P08 stage built from a job's captured settings: pinned weights and the runtime CV device."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.settings import Settings
from recallcam_worker.cv_weights import resolve_cv_weights
from recallcam_worker.perception import PerceptionError
from recallcam_worker.stages.perception import configured_perception_stage
from tests.test_perception_stage import (
    CAMERA,
    SOURCE,
    START,
    FakeStorage,
    FakeWriter,
    RedFigureDetector,
    config,
    context,
    make_clip,
    manifests,
    needs_ffmpeg,
)

WEIGHTS = b"synthetic detector weights"
PIN = "sha256:" + hashlib.sha256(WEIGHTS).hexdigest()


def weights_dir(tmp_path: Path, content: bytes = WEIGHTS) -> Path:
    folder = tmp_path / "weights"
    folder.mkdir()
    (folder / "detector.pt").write_bytes(content)
    return folder


def model(model_id="detector.pt", version=PIN) -> ModelSettings:
    return ModelSettings(model_id=model_id, model_version=version)


def test_pinned_weights_resolve_inside_the_configured_folder(tmp_path):
    folder = weights_dir(tmp_path)
    assert resolve_cv_weights(folder, model()) == folder / "detector.pt"


@pytest.mark.parametrize(
    ("candidate", "message"),
    [
        (model(model_id="../detector.pt"), "file name, not a path"),
        (model(model_id="sub/detector.pt"), "file name, not a path"),
        (model(model_id="..\\detector.pt"), "file name, not a path"),
        (model(model_id="detector.txt"), "detector weights file"),
        (model(version="8.3.0"), "sha256:<64 hex>"),
        (model(version="sha256:" + "A" * 64), "sha256:<64 hex>"),
        (model(version="REPLACE_CV_ARTIFACT_VERSION"), "sha256:<64 hex>"),
        (model(model_id="other.pt"), "missing from CV_WEIGHTS_DIR"),
        (model(version="sha256:" + "0" * 64), "do not match"),
    ],
)
def test_unpinned_misnamed_missing_or_altered_weights_are_refused(tmp_path, candidate, message):
    folder = weights_dir(tmp_path)
    with pytest.raises(PerceptionError, match=message.replace("<", ".").replace(">", ".")):
        resolve_cv_weights(folder, candidate)


class CapturedWriter(FakeWriter):
    """`execution_settings` binds the captured runtime policy, as DurableCheckpoints does."""

    def __init__(self, processing, runtime: dict):
        super().__init__(processing)
        self.runtime = runtime
        self.fenced_writes = 0

    def execution_settings(self, deployment: Settings) -> Settings:
        return deployment.model_copy(update=self.runtime)

    def artifact_write(self, action) -> None:
        self.fenced_writes += 1  # DurableCheckpoints checks the claim around the upload
        action()


class VideoRows:
    def __init__(self, byte_size: int):
        self.video = SimpleNamespace(
            camera_id=CAMERA,
            byte_size=byte_size,
            recording_start=START,
            upload_state="ready",
            source_bucket=SOURCE.bucket,
            object_key=SOURCE.key,
        )

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, _model, _key):
        return self.video


def pinned_config():
    return config().model_copy(update={"cv_model": model()})


def test_altered_weights_fail_before_the_detector_or_footage_is_touched(tmp_path):
    loaded = []
    deployment = Settings(_env_file=None, data_dir=tmp_path / "data")
    run = configured_perception_stage(
        VideoRows(1),
        FakeStorage(tmp_path / "never-read.mp4"),
        deployment,
        lambda weights, device: loaded.append(weights),
    )
    writer = CapturedWriter(
        pinned_config(), {"cv_weights_dir": weights_dir(tmp_path, b"replaced weights")}
    )
    with pytest.raises(PerceptionError, match="do not match"):
        run(context(), writer)
    assert loaded == [] and writer.saved == []


@needs_ffmpeg
def test_configured_stage_loads_pinned_weights_on_the_captured_device(tmp_path):
    clip = make_clip(tmp_path / "clip.mp4")
    storage = FakeStorage(clip)
    folder = weights_dir(tmp_path)
    loaded = []

    def load_detector(weights, device):
        loaded.append((weights, device))
        return RedFigureDetector()

    # The deployment says auto; the job captured cpu, so the captured policy wins.
    deployment = Settings(_env_file=None, data_dir=tmp_path / "data", cv_device="auto")
    writer = CapturedWriter(pinned_config(), {"cv_device": "cpu", "cv_weights_dir": folder})
    configured_perception_stage(VideoRows(clip.stat().st_size), storage, deployment, load_detector)(
        context(), writer
    )

    assert loaded == [(folder / "detector.pt", "cpu")]
    assert writer.saved and writer.saved[-1][2] == writer.saved[-1][3]
    assert writer.fenced_writes == len(writer.saved)  # every manifest upload was fenced
    outputs = manifests(storage, writer, tmp_path)
    assert any(m["tracks"] for m in outputs)
    assert all(m["state"]["cv_model"]["model_version"] == PIN for m in outputs)
