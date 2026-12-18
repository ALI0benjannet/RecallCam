"""P08 stage: detect, track and describe objects over the P06 CV frame stream.

Not registered in `STAGES` yet: live admission needs every stage and P15 publication, and
P09 (events, activity selection) still has to consume these outputs. Each batch writes one
object-storage manifest with its P01 `Detection` records, `TrackObservation` trajectories,
the `Track` records that ended in the batch and the engine state used to resume. PostgreSQL
tables for tracks and events are planned with P09, which needs them for SQL counts.
"""

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.perception import Detection, Track
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings
from recallcam_worker.perception import (
    PRODUCER,
    BatchOutput,
    Detector,
    PerceptionEngine,
    PerceptionError,
    PerceptionSettings,
)
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.preparation import Recording, describe_source, iter_cv_frames, plan_cv_batches
from recallcam_worker.stages.prepare import StoredRecording


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...

    def download(self, bucket: str, key: str, destination: Path, max_bytes: int) -> None: ...


MAX_MANIFEST_BYTES = 256 * 1024 * 1024


@dataclass
class PerceptionStage:
    storage: ObjectStorage
    recording: Callable[[JobContext], StoredRecording]
    settings: Settings
    detector: Detector
    perception: PerceptionSettings = field(default_factory=PerceptionSettings)
    frames_per_batch: int = 150
    detector_batch: int = 8
    batch_timeout_seconds: float = 600
    scale_width: int | None = None  # delivered width; boxes stay normalized to the original
    pixel_format: str = "bgr24"

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        config = writer.settings
        stored = self.recording(context)
        root = self.settings.data_dir / "perception"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"{context.job_id}-", dir=root) as scratch:
            folder = Path(scratch)
            original = folder / "original"
            self.storage.download(
                context.source.bucket, context.source.key, original, stored.byte_size
            )
            info = probe_video(original, self.settings)
            source = describe_source(
                Recording(
                    context.video_id,
                    context.camera_id,
                    context.index_revision_id,
                    stored.recording_start,
                    context.source,
                ),
                info,
            )
            batches = plan_cv_batches(
                source,
                video_start=info.relative_video_start,
                cv_fps=config.cv_fps,
                frames_per_batch=self.frames_per_batch,
            )
            state = None
            done = 0
            if writer.checkpoint:
                done = writer.checkpoint.batch_index + 1
                state = self._load_state(writer.checkpoint.output_manifest, folder)
            engine = PerceptionEngine(
                video_id=context.video_id,
                camera_id=context.camera_id,
                index_revision_id=context.index_revision_id,
                cv_fps=config.cv_fps,
                keyframe_interval=config.candidate_keyframe_interval_seconds,
                cv_model=config.cv_model,
                detector=self.detector,
                settings=self.perception,
                state=state,
            )
            total = sum(batch.expected for batch in batches)
            for batch in batches[done:]:
                frames = iter_cv_frames(
                    original,
                    source,
                    batch,
                    self.settings,
                    cv_fps=config.cv_fps,
                    timeout_seconds=self.batch_timeout_seconds,
                    scale_width=self.scale_width,
                    pixel_format=self.pixel_format,
                )
                output = engine.process(frames, self.detector_batch)
                last = batch.index == len(batches) - 1
                if last:
                    output.tracks.extend(engine.finish())
                manifest = self._write(context, batch.index, len(batches), output, engine, folder)
                writer.save(
                    batch.index,
                    manifest,
                    processed=engine.frames_done,
                    total=max(total, engine.frames_done),
                    unit="frames",
                )

    def _write(
        self,
        context: JobContext,
        index: int,
        count: int,
        output: BatchOutput,
        engine: PerceptionEngine,
        folder: Path,
    ) -> StorageReference:
        # Under videos/{id}/, so recording deletion and retention already remove it.
        reference = StorageReference(
            bucket=context.source.bucket,
            key=(
                f"videos/{context.video_id}/indexes/{context.index_revision_id}"
                f"/perception/{index:06d}.json"
            ),
            content_type="application/json",
        )
        document = {
            "producer_version": PRODUCER,
            "batch_index": index,
            "batch_count": count,
            "frames": output.frames,
            "detections": [d.model_dump(mode="json", by_alias=True) for d in output.detections],
            "observations": [o.model_dump(mode="json") for o in output.observations],
            "tracks": [t.model_dump(mode="json", by_alias=True) for t in output.tracks],
            "state": engine.to_state(),
        }
        path = folder / f"perception-{index:06d}.json"
        path.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        self.storage.upload(path, reference.bucket, reference.key, "application/json")
        path.unlink(missing_ok=True)
        return reference

    def _load_state(self, manifest: StorageReference, folder: Path) -> dict:
        path = folder / "checkpoint.json"
        self.storage.download(manifest.bucket, manifest.key, path, MAX_MANIFEST_BYTES)
        try:
            return json.loads(path.read_text(encoding="utf-8"))["state"]
        except (KeyError, ValueError) as error:
            raise PerceptionError("The perception checkpoint manifest is unreadable.") from error
        finally:
            path.unlink(missing_ok=True)


def load_manifest(path: Path) -> dict:
    """Read a batch manifest back as validated records, for P09 and evaluation."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        **data,
        "detections": [Detection.model_validate(d) for d in data["detections"]],
        "observations": [TrackObservation.model_validate(o) for o in data["observations"]],
        "tracks": [Track.model_validate(t) for t in data["tracks"]],
    }
