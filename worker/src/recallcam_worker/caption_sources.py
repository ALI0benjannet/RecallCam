"""Read committed P06/P09 handoffs, never scan unfinished object-storage prefixes."""

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.database.models import IndexingJob, JobStage, Video
from recallcam_shared.database.perception import load_events, load_tracks
from recallcam_worker.captioning import CaptionInputError

MAX_MANIFEST_BYTES = 32 * 1024**2


class CaptionStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...

    def download(self, bucket: str, key: str, destination: Path, max_bytes: int) -> None: ...

    def exists(self, bucket: str, key: str) -> bool: ...


def read_document(storage: CaptionStorage, reference: StorageReference) -> dict:
    with tempfile.TemporaryDirectory(prefix="caption-manifest-") as folder:
        path = Path(folder) / "manifest.json"
        storage.download(reference.bucket, reference.key, path, MAX_MANIFEST_BYTES)
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise CaptionInputError("Caption manifest exceeds the byte limit.")
        try:
            document = json.loads(path.read_bytes())
            if not isinstance(document, dict):
                raise ValueError
            return document
        except (ValueError, UnicodeError):
            raise CaptionInputError("Caption source manifest is unreadable.") from None


@dataclass(frozen=True)
class CaptionSources:
    source: VideoSource
    chunks: list[Chunk]
    selections: list[FrameSelection]
    frames: dict[UUID, FrameReference]
    tracks: list[Track]
    events: list[Event]


@dataclass
class ManifestCaptionSource:
    factory: sessionmaker
    storage: CaptionStorage

    def __call__(self, context: JobContext) -> CaptionSources:
        checkpoints = []
        with self.factory() as session:
            job = session.get(IndexingJob, context.job_id)
            video = session.get(Video, context.video_id)
            if (
                job is None
                or video is None
                or video.upload_state == "deleting"
                or job.video_id != context.video_id
                or job.index_revision_id != context.index_revision_id
                or job.config_revision != context.config_revision
                or video.camera_id != context.camera_id
                or (video.source_bucket, video.object_key)
                != (context.source.bucket, context.source.key)
            ):
                raise CaptionInputError("Caption sources belong to another execution.")
            for stage in (StageName.PREPARE, StageName.PERCEPTION):
                row = session.get(JobStage, (context.job_id, stage))
                if row is None or row.status != "succeeded" or not row.checkpoint:
                    raise CaptionInputError("Captioning requires committed P06 and P09 stages.")
                cp = Checkpoint.model_validate(row.checkpoint)
                if (cp.job_id, cp.index_revision_id, cp.config_revision, cp.stage) != (
                    context.job_id,
                    context.index_revision_id,
                    context.config_revision,
                    stage,
                ) or row.total_units not in (None, row.processed_units):
                    raise CaptionInputError("Caption source checkpoint does not match this job.")
                checkpoints.append(cp)
            tracks, events = load_tracks(session, context.index_revision_id), load_events(
                session, context.index_revision_id
            )
            recording_start = video.recording_start
        prepared, final, selected, frames = {}, {}, {}, {}
        source = None
        try:
            for cp in checkpoints:
                prefix = (
                    f"videos/{context.video_id}/indexes/{context.index_revision_id}/"
                    f"{cp.stage.value}/"
                )
                if (
                    cp.output_manifest.bucket != context.source.bucket
                    or cp.output_manifest.key != f"{prefix}{cp.batch_index:06d}.json"
                ):
                    raise CaptionInputError("Caption source manifest is outside its stage prefix.")
                for index in range(cp.batch_index + 1):
                    doc = read_document(
                        self.storage,
                        StorageReference(
                            bucket=context.source.bucket, key=f"{prefix}{index:06d}.json"
                        ),
                    )
                    if (
                        doc["batch_index"] != index
                        or doc["batch_count"] != cp.batch_index + 1
                        or not doc["producer_version"]
                    ):
                        raise CaptionInputError(
                            "Caption source batches are incomplete or reordered."
                        )
                    if cp.stage == StageName.PREPARE:
                        current = VideoSource.model_validate(doc["source"])
                        if source is not None and source != current:
                            raise CaptionInputError("Preparation source changed between batches.")
                        source = current
                        for frame in doc["frames"]:
                            item = FrameReference.model_validate(frame)
                            _insert(frames, item.frame_id, item)
                    for chunk in doc["chunks"]:
                        item = Chunk.model_validate(chunk)
                        _insert(
                            prepared if cp.stage == StageName.PREPARE else final,
                            item.chunk_id,
                            item,
                        )
                    if cp.stage == StageName.PERCEPTION:
                        for selection in doc["selections"]:
                            item = FrameSelection.model_validate(selection)
                            _insert(selected, item.chunk_id, item)
            if (
                not source
                or not final
                or set(final) != set(prepared)
                or set(final) != set(selected)
            ):
                raise CaptionInputError("Missing final chunks or selections in caption sources.")
            chunks = sorted(final.values(), key=lambda c: c.chunk_index)
            scope = context.video_id, context.camera_id, context.index_revision_id
            for record in [source, *frames.values(), *tracks, *events, *chunks, *selected.values()]:
                if (record.video_id, record.camera_id, record.index_revision_id) != scope:
                    raise CaptionInputError(
                        "Mixed recording, camera or revision in caption sources."
                    )
            if source.source != context.source or source.recording_start != recording_start:
                raise CaptionInputError("Preparation used a different original recording or clock.")
            origin = source.recording_start.timestamp()
            for frame in frames.values():
                if (
                    abs(frame.t_abs.timestamp() - origin - frame.t) > 0.001
                    or frame.t >= source.duration_seconds
                ):
                    raise CaptionInputError("Prepared frame does not match the original timeline.")
            for index, chunk in enumerate(chunks):
                if (
                    abs(chunk.t_start_abs.timestamp() - origin - chunk.t_start) > 0.001
                    or abs(chunk.t_end_abs.timestamp() - origin - chunk.t_end) > 0.001
                    or chunk.t_end > source.duration_seconds + 0.001
                ):
                    raise CaptionInputError("Final chunk does not match the original timeline.")
                if (
                    chunk.chunk_index != index
                    or chunk.boundary_status != "final"
                    or chunk.model_dump(exclude={"producer_version", "boundary_status"})
                    != prepared[chunk.chunk_id].model_dump(
                        exclude={"producer_version", "boundary_status"}
                    )
                ):
                    raise CaptionInputError("Final chunks do not match the P06 baseline handoff.")
                selection = selected[chunk.chunk_id]
                if (
                    not set(selection.visual_frame_ids + selection.vlm_frame_ids)
                    <= set(chunk.candidate_frame_ids) & frames.keys()
                ):
                    raise CaptionInputError("Selected caption frames are missing from preparation.")
            return CaptionSources(
                source, chunks, [selected[c.chunk_id] for c in chunks], frames, tracks, events
            )
        except (KeyError, TypeError, ValueError) as error:
            if isinstance(error, CaptionInputError):
                raise
            raise CaptionInputError("Invalid P06/P09 caption handoff.") from None


def _insert(records: dict, key, item) -> None:
    if key in records and records[key] != item:
        raise CaptionInputError("Conflicting duplicate caption source record.")
    records[key] = item
