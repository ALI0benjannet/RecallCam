"""Run the real perception stage (P08 + P09) on a local video file.

Storage, checkpoints and the database are replaced by local stand-ins, so an evaluation needs
no running services. The stage code, the CV frame stream and the manifests are unchanged.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.settings import Settings

from ..perception import Detector
from ..stages.perception import PerceptionStage, load_manifest
from ..stages.prepare import StoredRecording

BUCKET = "evaluation"


def evaluation_config(*, cv_model: str, cv_fps: float = 5) -> ProcessingConfig:
    """Production chunking defaults (10 s chunks, 2 s overlap, keyframe every 2 s)."""

    def model(model_id: str, **extra) -> ModelSettings:
        return ModelSettings(model_id=model_id, model_version="evaluation", **extra)

    return ProcessingConfig(
        producer_version="perception-eval/0.1",
        config_revision=f"perception-eval-{cv_model}-{cv_fps:g}fps",
        cv_fps=cv_fps,
        selection_policy_version="p09-selection/0.1",
        cv_model=model(cv_model),
        tracker=model("bytetrack-p08"),
        visual_embedding_model=model("unused", embedding_space="unused", dimensions=1),
        text_embedding_model=model("unused", embedding_space="unused", dimensions=1),
        vlm_model=model("unused", prompt_version="unused"),
        llm_model=model("unused", prompt_version="unused"),
    )


class _LocalStorage:
    def __init__(self, video: Path, folder: Path):
        self.video = video
        self.folder = folder

    def download(self, bucket: str, key: str, destination: Path, max_bytes: int) -> None:
        source = self.video if key.endswith("/original") else self.folder / key
        shutil.copyfile(source, destination)

    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None:
        target = self.folder / key
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


class _NullSession:
    def merge(self, row) -> None:  # tracks and events are read back from the manifests
        return None


class _LocalWriter:
    checkpoint = None

    def __init__(self, config: ProcessingConfig, camera: CameraConfiguration):
        self._config = config
        self._camera = camera
        self.saved: list[str] = []

    @property
    def settings(self) -> ProcessingConfig:
        return self._config

    @property
    def camera(self) -> CameraConfiguration:
        return self._camera

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        if persist is not None:
            persist(_NullSession())
        self.saved.append(manifest.key)


def run_perception(
    video: Path,
    camera: CameraConfiguration,
    detector: Detector,
    workdir: Path,
    *,
    config: ProcessingConfig,
    start: datetime,
    frames_per_batch: int = 150,
    scale_width: int | None = None,
) -> list[dict]:
    """Run the stage over ``video`` and return its validated batch manifests in order."""
    workdir.mkdir(parents=True, exist_ok=True)
    name = f"{video.parent.name}/{video.stem}"
    video_id = uuid5(NAMESPACE_URL, f"recallcam-eval/{name}")
    revision = uuid5(NAMESPACE_URL, f"recallcam-eval/{name}/{config.config_revision}")
    context = JobContext(
        producer_version="perception-eval/0.1",
        video_id=video_id,
        camera_id=camera.camera_id,
        index_revision_id=revision,
        job_id=uuid5(NAMESPACE_URL, f"recallcam-eval/{name}/job"),
        source=StorageReference(bucket=BUCKET, key=f"videos/{video_id}/original"),
        config_revision=config.config_revision,
        camera_config_revision=camera.configuration_id,
    )
    storage = _LocalStorage(video, workdir / "objects")
    stage = PerceptionStage(
        storage,
        lambda _: StoredRecording(start, video.stat().st_size),
        Settings(_env_file=None, data_dir=workdir / "data"),
        detector,
        frames_per_batch=frames_per_batch,
        scale_width=scale_width,
    )
    writer = _LocalWriter(config, camera)
    stage(context, writer)
    return [load_manifest(workdir / "objects" / key) for key in writer.saved]
