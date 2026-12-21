"""P08/P09 stage: detect, track and describe objects over the P06 CV frame stream, then
derive structured events from the trajectories and the job's camera configuration.

`configured_perception_stage` builds it from a job's captured settings: the profile's pinned
`cv_model` weights and the runtime `cv_device`. The production consumer registers it
through `processing_runtime.configured_stages`. Each batch writes one object-storage manifest with
its P01 `Detection` records, `TrackObservation` trajectories, the `Track` records and
`Event` records that ended in the batch and the state used to resume. The same batch's
tracks and events are written to PostgreSQL in the checkpoint transaction.
"""

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.perception import Detection, Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_shared.database.perception import save_perception
from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings
from recallcam_worker.cv_weights import resolve_cv_weights
from recallcam_worker.events import ChunkWindow, EventExtractor, EventSettings
from recallcam_worker.fenced_index import FencedStorage
from recallcam_worker.perception import (
    PRODUCER,
    BatchOutput,
    Detector,
    PerceptionEngine,
    PerceptionError,
    PerceptionSettings,
)
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.preparation import (
    CV_MAX_GAP_SECONDS,
    Recording,
    describe_source,
    iter_cv_frames,
    plan_cv_batches,
    plan_preparation,
)
from recallcam_worker.selection import SelectionBuilder, SelectionSettings
from recallcam_worker.stages.prepare import StoredRecording, recording_from_database


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...

    def download(self, bucket: str, key: str, destination: Path, max_bytes: int) -> None: ...


MAX_MANIFEST_BYTES = 256 * 1024 * 1024


def load_yolo(weights: Path, device: str) -> Detector:
    from recallcam_worker.yolo_detector import YoloDetector  # optional `perception` extra

    return YoloDetector(weights, device=device)


def configured_perception_stage(
    factory: sessionmaker,
    storage: ObjectStorage,
    settings: Settings,
    load_detector: Callable[[Path, str], Detector] = load_yolo,
):
    """Load the job's pinned detector once per video, on its captured CV device."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        effective = writer.execution_settings(settings)
        weights = resolve_cv_weights(effective.cv_weights_dir, writer.settings.cv_model)
        detector = load_detector(weights, effective.cv_device)
        # Manifest uploads take the P03 video lock, like P11 and P13 writes.
        fenced = FencedStorage(storage, writer)
        PerceptionStage(fenced, recording_from_database(factory), effective, detector)(
            context, writer
        )

    return run


@dataclass
class PerceptionStage:
    storage: ObjectStorage
    recording: Callable[[JobContext], StoredRecording]
    settings: Settings
    detector: Detector
    perception: PerceptionSettings = field(default_factory=PerceptionSettings)
    events: EventSettings = field(default_factory=EventSettings)
    selection: SelectionSettings = field(default_factory=SelectionSettings)
    frames_per_batch: int = 150
    detector_batch: int = 8
    batch_timeout_seconds: float = 600
    scale_width: int | None = None  # delivered width; boxes stay normalized to the original
    pixel_format: str = "bgr24"
    # Variable-rate and MPEG-1 originals skip short holes; longer ones fail the job.
    max_gap_seconds: float = CV_MAX_GAP_SECONDS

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
                video_end=info.video_end,
                cv_fps=config.cv_fps,
                frames_per_batch=self.frames_per_batch,
            )
            # The same plan as P06, so events cite the chunk IDs that P06 produced.
            chunks = plan_preparation(
                source,
                video_start=info.relative_video_start,
                video_end=info.video_end,
                chunk_seconds=config.chunk_duration_seconds,
                overlap_seconds=config.chunk_overlap_seconds,
                keyframe_interval=config.candidate_keyframe_interval_seconds,
                frames_per_batch=64,
            ).chunks
            state, event_state, selection_state = None, None, None
            done = 0
            if writer.checkpoint:
                done = writer.checkpoint.batch_index + 1
                state, event_state, selection_state = self._load_state(
                    writer.checkpoint.output_manifest, folder
                )
            recording_end = (
                min(source.duration_seconds, info.video_end)
                if info.video_end is not None
                else source.duration_seconds
            )
            engine = PerceptionEngine(
                video_id=context.video_id,
                camera_id=context.camera_id,
                index_revision_id=context.index_revision_id,
                cv_fps=config.cv_fps,
                recording_end=recording_end,
                keyframe_interval=config.candidate_keyframe_interval_seconds,
                cv_model=config.cv_model,
                detector=self.detector,
                settings=self.perception,
                state=state,
            )
            extractor = EventExtractor(
                camera=writer.camera,
                chunks=[ChunkWindow(c.chunk_id, c.t_start, c.t_end) for c in chunks],
                cv_fps=config.cv_fps,
                recording_end=recording_end,
                settings=self.events,
                state=event_state,
            )
            selector = SelectionBuilder(
                chunks=chunks, settings=self.selection, state=selection_state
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
                    max_gap_seconds=self.max_gap_seconds,
                )
                position = [batch.t_start]
                output = engine.process(_tap(frames, selector, position), self.detector_batch)
                last = batch.index == len(batches) - 1
                if last:
                    output.tracks.extend(engine.finish())
                events = self._events(context, extractor, output)
                selected = self._select(
                    selector, extractor, output, events, config, position[0], last
                )
                manifest = self._write(
                    context,
                    batch.index,
                    len(batches),
                    {
                        "frames": output.frames,
                        "detections": [
                            d.model_dump(mode="json", by_alias=True) for d in output.detections
                        ],
                        "observations": [o.model_dump(mode="json") for o in output.observations],
                        "tracks": [t.model_dump(mode="json", by_alias=True) for t in output.tracks],
                        "events": [e.model_dump(mode="json", by_alias=True) for e in events],
                        "chunks": [c.model_dump(mode="json") for c, _ in selected],
                        "selections": [s.model_dump(mode="json") for _, s in selected],
                        "state": engine.to_state(),
                        "event_state": extractor.to_state(),
                        "selection_state": selector.to_state(),
                    },
                    folder,
                )
                writer.save(
                    batch.index,
                    manifest,
                    processed=engine.frames_done,
                    # Slots without a frame are skipped, so the final batch closes the
                    # count on the frames actually processed (P10-P14 require equality).
                    total=engine.frames_done if last else max(total, engine.frames_done),
                    unit="frames",
                    persist=lambda session, t=output.tracks, e=events: save_perception(
                        session, t, e
                    ),
                )

    @staticmethod
    def _events(context: JobContext, extractor: EventExtractor, output: BatchOutput) -> list[Event]:
        events: list[Event] = []
        for observation in sorted(output.observations, key=lambda o: (o.t, o.track_id)):
            info = output.info[observation.detection_id]
            events.extend(extractor.observe(observation, info.object_class, info.confidence))
        for track in output.tracks:
            events.extend(
                extractor.end(
                    track.track_id, context.video_id, context.camera_id, context.index_revision_id
                )
            )
        return sorted(events, key=lambda e: (e.t, str(e.event_id)))

    @staticmethod
    def _select(
        selector: SelectionBuilder,
        extractor: EventExtractor,
        output: BatchOutput,
        events: list[Event],
        config,
        position: float,
        last: bool,
    ) -> list[tuple[Chunk, FrameSelection]]:
        for observation in sorted(output.observations, key=lambda o: (o.t, o.track_id)):
            selector.observation(observation)
        last_seen = {}
        for observation in output.observations:
            last_seen[observation.track_id] = max(
                last_seen.get(observation.track_id, observation.t), observation.t
            )
        for track in output.tracks:
            selector.track_ended(
                track.track_id, last_seen.get(track.track_id, track.t_end - 1 / config.cv_fps)
            )
        selector.events(events)
        selector.ongoing_stays(extractor.ongoing(position))
        return selector.finish() if last else selector.advance(position)

    def _write(
        self,
        context: JobContext,
        index: int,
        count: int,
        parts: dict,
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
        document = {"producer_version": PRODUCER, "batch_index": index, "batch_count": count}
        document.update(parts)
        path = folder / f"perception-{index:06d}.json"
        path.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        self.storage.upload(path, reference.bucket, reference.key, "application/json")
        path.unlink(missing_ok=True)
        return reference

    def _load_state(self, manifest: StorageReference, folder: Path) -> tuple[dict, dict, dict]:
        path = folder / "checkpoint.json"
        self.storage.download(manifest.bucket, manifest.key, path, MAX_MANIFEST_BYTES)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            return document["state"], document["event_state"], document["selection_state"]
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
        "events": [Event.model_validate(e) for e in data["events"]],
        "chunks": [Chunk.model_validate(c) for c in data["chunks"]],
        "selections": [FrameSelection.model_validate(s) for s in data["selections"]],
    }


def _tap(frames, selector: SelectionBuilder, position: list[float]):
    """Pass each CV frame to the selection (chunk opening, keyframe signatures) on its way."""
    for frame in frames:
        selector.frame(frame)
        position[0] = frame.reference.t
        yield frame
