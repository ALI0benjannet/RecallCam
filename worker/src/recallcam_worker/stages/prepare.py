"""P06 stage: probe the original, then checkpoint candidate frames in bounded batches.

`configured_prepare_stage` builds it for a job: the captured runtime settings, the recording
looked up in PostgreSQL and every upload fenced by the P03 video lock. The production
consumer registers it through `processing_runtime.configured_stages`.
Chunk and frame records are written to per-batch object-storage manifests; PostgreSQL
tables for them are a pending proposal (see docs/Video_Preparation.md).
"""

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.database.models import Video
from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings
from recallcam_worker.fenced_index import FencedStorage
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.preparation import (
    PRODUCER,
    PlannedBatch,
    PreparationError,
    PreparationPlan,
    Recording,
    describe_source,
    extract_frames,
    frame_reference,
    frame_window,
    plan_preparation,
)


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...

    def download(self, bucket: str, key: str, destination: Path, max_bytes: int) -> None: ...


@dataclass(frozen=True)
class StoredRecording:
    recording_start: datetime
    byte_size: int


def recording_from_database(factory: sessionmaker) -> Callable[[JobContext], StoredRecording]:
    def lookup(context: JobContext) -> StoredRecording:
        with factory() as session:
            video = session.get(Video, context.video_id)
            if (
                video is None
                or video.camera_id != context.camera_id
                or not video.byte_size
                or video.upload_state == "deleting"
                or (video.source_bucket, video.object_key)
                != (context.source.bucket, context.source.key)
            ):
                raise PreparationError("The recording is unavailable for preparation.")
            return StoredRecording(video.recording_start, video.byte_size)

    return lookup


def configured_prepare_stage(factory: sessionmaker, storage: ObjectStorage, settings: Settings):
    """P06 for one job: captured runtime settings, and frame and manifest uploads fenced."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        effective = writer.execution_settings(settings)
        PrepareStage(FencedStorage(storage, writer), recording_from_database(factory), effective)(
            context, writer
        )

    return run


@dataclass
class PrepareStage:
    storage: ObjectStorage
    recording: Callable[[JobContext], StoredRecording]
    settings: Settings
    frames_per_batch: int = 64
    batch_timeout_seconds: float = 600

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        config = writer.settings
        stored = self.recording(context)
        root = self.settings.data_dir / "preparation"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"{context.job_id}-", dir=root) as scratch:
            original = Path(scratch) / "original"
            self.storage.download(
                context.source.bucket, context.source.key, original, stored.byte_size
            )
            info = probe_video(original, self.settings)
            recording = Recording(
                context.video_id,
                context.camera_id,
                context.index_revision_id,
                stored.recording_start,
                context.source,
            )
            plan = plan_preparation(
                describe_source(recording, info),
                video_start=info.relative_video_start,
                video_end=info.video_end,
                chunk_seconds=config.chunk_duration_seconds,
                overlap_seconds=config.chunk_overlap_seconds,
                keyframe_interval=config.candidate_keyframe_interval_seconds,
                frames_per_batch=self.frames_per_batch,
            )
            # One CV slot: a candidate frame and the CV frame at the same instant are the
            # same picture, with one ID and one rule for late starts and small holes.
            window = frame_window(config.cv_fps, config.candidate_keyframe_interval_seconds)
            done = writer.checkpoint.batch_index + 1 if writer.checkpoint else 0
            for batch in plan.batches[done:]:
                manifest = self._prepare_batch(
                    context, plan, batch, original, Path(scratch), window
                )
                writer.save(
                    batch.index,
                    manifest,
                    processed=batch.frames_done,
                    total=len(plan.frames),
                    unit="frames",
                )

    def _prepare_batch(
        self,
        context: JobContext,
        plan: PreparationPlan,
        batch: PlannedBatch,
        original: Path,
        scratch: Path,
        window: float,
    ) -> StorageReference:
        source = plan.source
        folder = scratch / f"batch-{batch.index:06d}"
        decoded = extract_frames(
            original,
            batch.frames,
            source.frame_rate,
            folder,
            self.settings,
            timeout_seconds=self.batch_timeout_seconds,
            window_seconds=window,
        )
        references = []
        # Frames first: a checkpoint never points at a manifest with missing images.
        for item in decoded:
            reference = frame_reference(source, item)
            assert reference.storage is not None
            self.storage.upload(
                item.path,
                reference.storage.bucket,
                reference.storage.key,
                reference.storage.content_type or "image/jpeg",
            )
            references.append(reference)
        manifest = StorageReference(
            bucket=context.source.bucket,
            key=(
                f"videos/{context.video_id}/indexes/{context.index_revision_id}"
                f"/prepare/{batch.index:06d}.json"
            ),
            content_type="application/json",
        )
        body = {
            "producer_version": PRODUCER,
            "batch_index": batch.index,
            "batch_count": len(plan.batches),
            "video_start": plan.video_start,
            "source": source.model_dump(mode="json"),
            "frames": [r.model_dump(mode="json") for r in references],
            "chunks": [c.model_dump(mode="json") for c in batch.chunks],
        }
        path = folder / "manifest.json"
        path.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
        self.storage.upload(path, manifest.bucket, manifest.key, "application/json")
        for item in decoded:
            item.path.unlink(missing_ok=True)
        return manifest


def load_manifest(path: Path) -> dict:
    """Parse a stored batch manifest back into validated P01 records."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        **data,
        "source": VideoSource.model_validate(data["source"]),
        "frames": [FrameReference.model_validate(f) for f in data["frames"]],
        "chunks": [Chunk.model_validate(c) for c in data["chunks"]],
    }
