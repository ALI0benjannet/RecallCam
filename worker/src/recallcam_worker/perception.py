"""P08 perception: detection, tracking, colour attributes and carried-object association.

The detector is injected (`Detector`); `yolo_detector.YoloDetector` is the YOLO adapter. The
engine consumes P06 CV frames in time order and produces P01 `Detection` and `Track`
records plus `TrackObservation` trajectories for P09. Its state is a JSON document saved in
each batch manifest, so a resumed job reproduces the same IDs as an uninterrupted run.

A track becomes a `Track` record when the tracker ends it (lost beyond its buffer, or the
end of the recording), so the saved state stays bounded on camera-day recordings.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.enums import ObjectClass
from recallcam_shared.contracts.perception import (
    BoundingBox,
    CarriedObject,
    Detection,
    Track,
    TrackAttributes,
)
from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_worker.colours import (
    LOWER_BODY,
    UPPER_BODY,
    WHOLE_OBJECT,
    ColourVotes,
    region_colour,
)
from recallcam_worker.preparation import CVFrame
from recallcam_worker.timeline import observation_end, recording_bound
from recallcam_worker.tracking import Box, ByteTracker, FrameAssignment, TrackerSettings, TrackInput

PRODUCER = "p08-perception/0.2"
STATE_VERSION = 3
BAGS = frozenset({ObjectClass.BACKPACK, ObjectClass.HANDBAG, ObjectClass.SUITCASE})


class PerceptionError(ValueError):
    """Invalid perception input or checkpoint; the message contains no paths or secrets."""


@dataclass(frozen=True)
class RawDetection:
    object_class: ObjectClass
    confidence: float
    box: Box  # normalized (x1, y1, x2, y2) in the original viewpoint


class Detector(Protocol):
    def detect(self, frames: Sequence[CVFrame]) -> list[list[RawDetection]]:
        """One list of detections per frame, in the same order."""
        ...


@dataclass(frozen=True)
class PerceptionSettings:
    tracker: TrackerSettings = field(default_factory=TrackerSettings)
    store_threshold: float = 0.3  # untracked detections below this are not stored
    attribute_every: int = 5  # sample colours on every Nth CV frame of a track
    min_attribute_height_px: int = 40  # in the delivered frame
    carried_min_overlap: float = 0.5  # share of the bag inside the widened person box
    carried_min_frames: int = 3
    carried_min_ratio: float = 0.5  # share of the bag's frames spent with that person
    colour_min_samples: int = 3
    colour_min_confidence: float = 0.5

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Summary:
    """Everything needed to emit a `Track` record when its track ends."""

    object_class: str
    first_t: float
    first_t_abs: str
    first_slot: int
    last_t: float
    score_sum: float = 0.0
    hits: int = 0
    keyframes: list[str] = field(default_factory=list)
    upper: dict = field(default_factory=lambda: ColourVotes.empty().to_state())
    lower: dict = field(default_factory=lambda: ColourVotes.empty().to_state())
    whole: dict = field(default_factory=lambda: ColourVotes.empty().to_state())
    bag_frames: int = 0
    carriers: dict[str, int] = field(default_factory=dict)  # person track ID → frames
    closed: bool = False  # a closed bag kept only until its possible carriers are emitted


@dataclass(frozen=True)
class ObservationInfo:
    """Class and detection score of an emitted observation, for P09 events."""

    object_class: str
    confidence: float


@dataclass
class BatchOutput:
    detections: list[Detection] = field(default_factory=list)
    observations: list[TrackObservation] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    frames: int = 0
    # Keyed by detection ID; covers every observation in `observations`.
    info: dict[UUID, ObservationInfo] = field(default_factory=dict)


def _clip(box: Box) -> Box | None:
    x1, y1, x2, y2 = (min(1.0, max(0.0, value)) for value in box)
    return (x1, y1, x2, y2) if x2 - x1 > 1e-6 and y2 - y1 > 1e-6 else None


def _bbox(box: Box) -> BoundingBox:
    x1, y1, x2, y2 = box
    return BoundingBox(
        x=round(x1, 6), y=round(y1, 6), width=round(x2 - x1, 6), height=round(y2 - y1, 6)
    )


def _containment(bag: Box, person: Box, widen: float = 0.15) -> float:
    margin = (person[2] - person[0]) * widen
    left, right = person[0] - margin, person[2] + margin
    width = min(bag[2], right) - max(bag[0], left)
    height = min(bag[3], person[3]) - max(bag[1], person[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height / ((bag[2] - bag[0]) * (bag[3] - bag[1]))


class PerceptionEngine:
    def __init__(
        self,
        *,
        video_id: UUID,
        camera_id: UUID,
        index_revision_id: UUID,
        cv_fps: float,
        recording_end: float,
        keyframe_interval: float,
        cv_model: ModelSettings,
        detector: Detector,
        settings: PerceptionSettings | None = None,
        state: dict[str, Any] | None = None,
    ):
        self.scope = {
            "producer_version": PRODUCER,
            "video_id": video_id,
            "camera_id": camera_id,
            "index_revision_id": index_revision_id,
        }
        self.recording_end = recording_bound(recording_end)
        self.cv_fps = cv_fps
        steps = keyframe_interval * cv_fps
        # CV frames on the candidate-keyframe grid share P06's stored frame IDs.
        self.keyframe_step = round(steps) if abs(steps - round(steps)) < 1e-9 else None
        self.cv_model = cv_model
        self.detector = detector
        self.settings = settings or PerceptionSettings()
        self.tracker = ByteTracker(self.settings.tracker, cv_fps)
        self.summaries: dict[int, _Summary] = {}
        self.pending: dict[
            int, list[tuple[Detection | None, TrackObservation, ObservationInfo]]
        ] = {}
        self.frames_done = 0
        if state is not None:
            self._restore(state)

    # --- Public API ---------------------------------------------------------------------

    def process(self, frames: Iterable[CVFrame], detector_batch: int = 8) -> BatchOutput:
        output = BatchOutput()
        buffer: list[CVFrame] = []
        for frame in frames:
            buffer.append(frame)
            if len(buffer) >= detector_batch:
                self._run(buffer, output)
                buffer = []
        if buffer:
            self._run(buffer, output)
        return output

    def finish(self) -> list[Track]:
        """End of recording: emit every remaining confirmed track."""
        return self._emit(self.tracker.finish(), final=True)

    def to_state(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "settings": self.settings.as_dict(),
            "cv_fps": self.cv_fps,
            "recording_end": self.recording_end,
            "cv_model": self.cv_model.model_dump(mode="json"),
            "frames_done": self.frames_done,
            "tracker": self.tracker.to_state(),
            "summaries": {str(k): asdict(v) for k, v in self.summaries.items()},
            "pending": {
                str(track): [
                    [
                        d.model_dump(mode="json", by_alias=True) if d else None,
                        o.model_dump(mode="json"),
                        asdict(i),
                    ]
                    for d, o, i in items
                ]
                for track, items in self.pending.items()
            },
        }

    # --- Frame processing ---------------------------------------------------------------

    def _restore(self, state: dict[str, Any]) -> None:
        if state.get("version") != STATE_VERSION:
            raise PerceptionError("Unsupported perception checkpoint version.")
        if (
            state["settings"] != self.settings.as_dict()
            or state["recording_end"] != self.recording_end
            or state["cv_fps"] != self.cv_fps
            or state["cv_model"] != self.cv_model.model_dump(mode="json")
        ):
            raise PerceptionError("Perception settings changed since the checkpoint.")
        self.frames_done = state["frames_done"]
        self.tracker = ByteTracker.from_state(state["tracker"], self.settings.tracker)
        self.summaries = {int(k): _Summary(**v) for k, v in state["summaries"].items()}
        self.pending = {
            int(track): [
                (
                    Detection.model_validate(d) if d else None,
                    TrackObservation.model_validate(o),
                    ObservationInfo(**i),
                )
                for d, o, i in items
            ]
            for track, items in state["pending"].items()
        }

    def _run(self, frames: list[CVFrame], output: BatchOutput) -> None:
        results = self.detector.detect(frames)
        if len(results) != len(frames):
            raise PerceptionError("The detector returned results for a different frame count.")
        for frame, raw in zip(frames, results, strict=True):
            self._frame(frame, raw, output)
            self.frames_done += 1
            output.frames += 1

    def _detection_id(self, frame_id: UUID, index: int) -> UUID:
        model = f"{self.cv_model.model_id}@{self.cv_model.model_version}"
        name = f"recallcam:p08:{self.scope['index_revision_id']}:{frame_id}:{model}:{index}"
        return uuid5(NAMESPACE_URL, name)

    def _frame(self, frame: CVFrame, raw: list[RawDetection], output: BatchOutput) -> None:
        reference = frame.reference
        if not 0 <= reference.t < self.recording_end:
            raise PerceptionError("A CV frame lies outside the recording timeline.")
        slot = math.floor(reference.t * self.cv_fps + 1e-6)
        boxes = []
        for item in raw:
            box = _clip(item.box)
            if box is not None and 0 <= item.confidence <= 1:
                boxes.append((item, box))
        # Deterministic order so detection IDs are reproducible on replay.
        boxes.sort(key=lambda pair: (-pair[0].confidence, pair[0].object_class.value, pair[1]))
        detections = [
            Detection(
                **self.scope,
                frame_id=reference.frame_id,
                detection_id=self._detection_id(reference.frame_id, index),
                object_class=item.object_class,
                confidence=round(item.confidence, 6),
                bbox=_bbox(box),
            )
            for index, (item, box) in enumerate(boxes)
        ]
        inputs = [
            TrackInput(index, item.object_class.value, item.confidence, box)
            for index, (item, box) in enumerate(boxes)
            if item.confidence >= self.settings.tracker.low_threshold
        ]
        assigned = {a.key: a for a in self.tracker.update(slot, inputs)}
        confirmed_boxes: dict[int, tuple[str, Box]] = {}

        for index, (item, box) in enumerate(boxes):
            detection = detections[index]
            assignment = assigned.get(index)
            emit_now = item.confidence >= self.settings.store_threshold
            if assignment is None:
                if emit_now:
                    output.detections.append(detection)
                continue
            self._observe(assignment, item, box, frame, slot)
            observation = TrackObservation(
                **self.scope,
                frame_id=reference.frame_id,
                detection_id=detection.detection_id,
                track_id=assignment.track_id,
                t=reference.t,
                t_abs=reference.t_abs,
                bbox=detection.bbox,
            )
            info = ObservationInfo(item.object_class.value, round(item.confidence, 6))
            if assignment.confirmed:
                if assignment.newly_confirmed:
                    for earlier, earlier_observation, earlier_info in self.pending.pop(
                        assignment.track_id, []
                    ):
                        if earlier is not None:
                            output.detections.append(earlier)
                        output.observations.append(earlier_observation)
                        output.info[earlier_observation.detection_id] = earlier_info
                output.detections.append(detection)
                output.observations.append(observation)
                output.info[detection.detection_id] = info
                confirmed_boxes[assignment.track_id] = (item.object_class.value, box)
            else:
                if emit_now:
                    output.detections.append(detection)
                self.pending.setdefault(assignment.track_id, []).append(
                    (None if emit_now else detection, observation, info)
                )

        self._associate(confirmed_boxes)
        # Unconfirmed tracks that the tracker discarded leave no trace.
        active = {track.track_id for track in self.tracker.tracks}
        for track_id in [t for t in self.pending if t not in active]:
            del self.pending[track_id]
            self.summaries.pop(track_id, None)
        output.tracks.extend(self._emit(self.tracker.drain_removed(), final=False))

    def _observe(
        self, assignment: FrameAssignment, item: RawDetection, box: Box, frame: CVFrame, slot: int
    ) -> None:
        object_class = item.object_class.value
        summary = self.summaries.get(assignment.track_id)
        reference = frame.reference
        if summary is None:
            summary = _Summary(
                object_class=object_class,
                first_t=reference.t,
                first_t_abs=reference.t_abs.isoformat(),
                first_slot=slot,
                last_t=reference.t,
            )
            self.summaries[assignment.track_id] = summary
        summary.last_t = reference.t
        summary.hits += 1
        summary.score_sum += item.confidence
        if self.keyframe_step and slot % self.keyframe_step == 0:
            summary.keyframes.append(str(reference.frame_id))
        settings = self.settings
        tall_enough = (box[3] - box[1]) * frame.height >= settings.min_attribute_height_px
        if (slot - summary.first_slot) % settings.attribute_every or not tall_enough:
            return
        sample = (frame.image, frame.width, frame.height, frame.pixel_format, box)
        if object_class == ObjectClass.PERSON.value:
            for name, region in (("upper", UPPER_BODY), ("lower", LOWER_BODY)):
                votes = ColourVotes.from_state(getattr(summary, name))
                votes.add(region_colour(*sample, region))
                setattr(summary, name, votes.to_state())
        else:
            votes = ColourVotes.from_state(summary.whole)
            votes.add(region_colour(*sample, WHOLE_OBJECT))
            summary.whole = votes.to_state()

    def _associate(self, boxes: dict[int, tuple[str, Box]]) -> None:
        persons = [(t, b) for t, (c, b) in boxes.items() if c == ObjectClass.PERSON.value]
        for track_id, (object_class, bag) in boxes.items():
            if ObjectClass(object_class) not in BAGS:
                continue
            summary = self.summaries[track_id]
            summary.bag_frames += 1
            scored = [(_containment(bag, person), -person_id) for person_id, person in persons]
            best = max(scored, default=None)
            if best and best[0] >= self.settings.carried_min_overlap:
                key = str(-best[1])
                summary.carriers[key] = summary.carriers.get(key, 0) + 1

    # --- Track records ------------------------------------------------------------------

    def _carrier(self, summary: _Summary) -> tuple[int, float] | None:
        if not summary.carriers or not summary.bag_frames:
            return None
        person, frames = max(summary.carriers.items(), key=lambda item: (item[1], -int(item[0])))
        ratio = frames / summary.bag_frames
        if frames >= self.settings.carried_min_frames and ratio >= self.settings.carried_min_ratio:
            return int(person), round(min(1.0, ratio), 4)
        return None

    def _colour(self, votes: dict) -> tuple[Any, float] | None:
        return ColourVotes.from_state(votes).decide(
            min_samples=self.settings.colour_min_samples,
            min_confidence=self.settings.colour_min_confidence,
        )

    def _emit(self, ended: list[int], *, final: bool) -> list[Track]:
        records = []
        for track_id in sorted(ended):
            summary = self.summaries.get(track_id)
            if summary is None or summary.closed:
                continue
            records.append(self._record(track_id, summary))
            summary.closed = True
        # Keep a closed bag only while a person it may belong to has not been emitted yet.
        open_persons = {
            t for t, s in self.summaries.items() if not s.closed and s.object_class == "person"
        }
        for track_id, summary in list(self.summaries.items()):
            if not summary.closed:
                continue
            waiting = summary.object_class != "person" and any(
                int(person) in open_persons for person in summary.carriers
            )
            if final or not waiting:
                del self.summaries[track_id]
        return records

    def _record(self, track_id: int, summary: _Summary) -> Track:
        attributes: dict[str, Any] = {}
        if summary.object_class == ObjectClass.PERSON.value:
            for name in ("upper", "lower"):
                decided = self._colour(getattr(summary, name))
                if decided:
                    attributes[f"{name}_colour"], attributes[f"{name}_colour_confidence"] = decided
            carried = []
            for bag_id, bag in sorted(self.summaries.items()):
                link = self._carrier(bag) if ObjectClass(bag.object_class) in BAGS else None
                if link and link[0] == track_id:
                    colour = self._colour(bag.whole)
                    carried.append(
                        CarriedObject(
                            track_id=bag_id,
                            object_class=ObjectClass(bag.object_class),
                            colour=colour[0] if colour else None,
                            confidence=link[1],
                        )
                    )
            attributes["carried"] = carried
        else:
            decided = self._colour(summary.whole)
            if decided:
                attributes["colour"], attributes["colour_confidence"] = decided
        start_abs = datetime.fromisoformat(summary.first_t_abs)
        t_end = observation_end(summary.last_t, 1 / self.cv_fps, self.recording_end)
        return Track(
            **self.scope,
            t_start=summary.first_t,
            t_end=t_end,
            t_start_abs=start_abs,
            t_end_abs=start_abs + timedelta(seconds=t_end - summary.first_t),
            track_id=track_id,
            object_class=ObjectClass(summary.object_class),
            confidence=round(min(1.0, summary.score_sum / max(1, summary.hits)), 6),
            attributes=TrackAttributes(**attributes),
            observation_frame_ids=list(dict.fromkeys(UUID(f) for f in summary.keyframes)),
        )
