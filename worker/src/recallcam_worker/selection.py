"""P09 activity and redundancy selection: final chunks and P01 `FrameSelection` records.

Boundaries. Chunks keep the P06 fixed baseline (`chunk_duration_seconds` with overlap) and
become `final`. Static periods are compressed through the selection (one representative
visual frame, no VLM request) rather than by merging chunks, so the chunk IDs already cited
by events and evidence stay valid. Adaptive merging is a later, coordinated change.

Status of a chunk (specification M1, Sequential pipeline §3.2):

- ``active``: a new track, a line crossing, a zone change, a track that moves, or a track
  that ends (an object leaves or disappears).
- ``uncertain``: no tracked activity, but the scene changed (a possible detector miss) or a
  periodic fallback check is due after a long static period.
- ``static``: otherwise. Long stays (dwell, stopped vehicles, loitering) are recorded as a
  reason without forcing new captions of an equivalent view.

VLM frames are the candidate keyframes around each change (before and after a crossing, so
a single still never has to prove an entry), the first appearance and last sighting of
tracks, then redundant views are removed using a 16×9 luminance signature and the visible
track set, up to `max_vlm_frames`. Visual frames (P10) keep every non-redundant candidate of
an active or uncertain chunk and one representative of a static chunk. All frames are P06
candidate keyframes, whose JPEGs are stored.

A chunk is finalized once the CV stream is `finalize_lag_seconds` past its end, so the
state holds at most a few chunks. Its `event_ids` are the events known by then: every
instantaneous event and duration events that have already ended. Longer stays are still
linked to the chunk through each `Event.chunk_ids`.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import Event
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_worker.preparation import CVFrame

PRODUCER = "p09-selection/0.1"
STATE_VERSION = 1
SIGNATURE_COLUMNS, SIGNATURE_ROWS = 16, 9
CROSSINGS = {EventType.ENTRY.value, EventType.EXIT.value}
ZONE_CHANGES = {EventType.ZONE_ENTER.value, EventType.ZONE_EXIT.value}
STAYS = {EventType.DWELL.value, EventType.STOP.value, EventType.LOITERING.value}
ACTIVE_REASONS = ("new_track", "line_crossing", "zone_change", "motion", "object_change")


def signature(frame: CVFrame) -> list[int]:
    """16×9 grid of mean luminance (0–255), four samples per cell; for scene comparison."""
    channels = {"rgb24": (0, 1, 2), "bgr24": (2, 1, 0)}.get(frame.pixel_format)
    if channels is None:
        raise ValueError(f"Signatures need rgb24 or bgr24 frames, not {frame.pixel_format}.")
    red, green, blue = channels
    width, height, data = frame.width, frame.height, frame.image
    values = []
    for row in range(SIGNATURE_ROWS):
        for column in range(SIGNATURE_COLUMNS):
            total = 0.0
            for dy in (0.25, 0.75):
                for dx in (0.25, 0.75):
                    x = min(width - 1, int((column + dx) / SIGNATURE_COLUMNS * width))
                    y = min(height - 1, int((row + dy) / SIGNATURE_ROWS * height))
                    offset = (y * width + x) * 3
                    total += (
                        0.299 * data[offset + red]
                        + 0.587 * data[offset + green]
                        + 0.114 * data[offset + blue]
                    )
            values.append(round(total / 4))
    return values


def difference(a: Sequence[int] | None, b: Sequence[int] | None) -> float | None:
    """Mean absolute luminance difference, or ``None`` when a signature is unknown."""
    if a is None or b is None:
        return None
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


@dataclass(frozen=True)
class SelectionSettings:
    scene_change_threshold: float = 12.0  # mean luminance difference, 0–255
    redundancy_threshold: float = 6.0
    motion_threshold: float = 0.03  # centre displacement in a chunk, normalized
    max_vlm_frames: int = 4
    fallback_interval_seconds: float = 300.0
    finalize_lag_seconds: float = 4.0  # covers the tracker's lost buffer before a track ends

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Candidate:
    frame_id: str
    t: float
    signature: list[int] | None = None
    tracks: dict[str, list[float]] = field(default_factory=dict)  # track → centre


@dataclass
class _Pending:
    chunk: dict  # P01 Chunk as JSON
    candidates: list[_Candidate]
    reasons: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    priority: dict[str, int] = field(default_factory=dict)  # frame → priority (lower first)
    motion: dict[str, list[float]] = field(default_factory=dict)  # track → [x0, y0, x1, y1]


class SelectionBuilder:
    def __init__(
        self,
        *,
        chunks: Sequence[Chunk],
        settings: SelectionSettings | None = None,
        state: dict[str, Any] | None = None,
    ):
        self.settings = settings or SelectionSettings()
        self.chunks = sorted(chunks, key=lambda chunk: chunk.chunk_index)
        self.starts = [chunk.t_start for chunk in self.chunks]
        self.pending: dict[int, _Pending] = {}
        self.next_chunk = 0  # index into self.chunks of the next chunk to open
        self.seen_tracks: set[int] = set()
        self.previous_signature: list[int] | None = None
        self.last_check_t = 0.0
        self.last_finalized = -1
        if state is not None:
            self._restore(state)

    # --- State ---------------------------------------------------------------------------

    def to_state(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "settings": self.settings.as_dict(),
            "chunk_count": len(self.chunks),
            "pending": {str(k): asdict(v) for k, v in self.pending.items()},
            "next_chunk": self.next_chunk,
            "seen_tracks": sorted(self.seen_tracks),
            "previous_signature": self.previous_signature,
            "last_check_t": self.last_check_t,
            "last_finalized": self.last_finalized,
        }

    def _restore(self, state: dict[str, Any]) -> None:
        if state.get("version") != STATE_VERSION:
            raise ValueError("Unsupported selection checkpoint version.")
        if state["settings"] != self.settings.as_dict() or state["chunk_count"] != len(self.chunks):
            raise ValueError("Selection settings or chunk plan changed since the checkpoint.")
        self.pending = {
            int(k): _Pending(
                chunk=v["chunk"],
                candidates=[_Candidate(**c) for c in v["candidates"]],
                reasons=v["reasons"],
                events=v["events"],
                priority=v["priority"],
                motion=v["motion"],
            )
            for k, v in state["pending"].items()
        }
        self.next_chunk = state["next_chunk"]
        self.seen_tracks = set(state["seen_tracks"])
        self.previous_signature = state["previous_signature"]
        self.last_check_t = state["last_check_t"]
        self.last_finalized = state["last_finalized"]

    # --- Inputs --------------------------------------------------------------------------

    def _open_until(self, t: float) -> None:
        while self.next_chunk < len(self.chunks) and self.chunks[self.next_chunk].t_start <= t:
            chunk = self.chunks[self.next_chunk]
            self.pending[self.next_chunk] = _Pending(
                chunk=chunk.model_dump(mode="json"),
                candidates=[_Candidate(str(f), -1.0) for f in chunk.candidate_frame_ids],
            )
            self.next_chunk += 1

    def _containing(self, t: float, t_end: float | None = None) -> list[_Pending]:
        found = []
        for index, item in self.pending.items():
            chunk = self.chunks[index]
            if t_end is None:
                if chunk.t_start <= t < chunk.t_end:
                    found.append(item)
            elif chunk.t_start < t_end and t < chunk.t_end:
                found.append(item)
        return found

    def frame(self, frame: CVFrame) -> None:
        """Every CV frame in time order: opens chunks and signs candidate keyframes."""
        t = frame.reference.t
        self._open_until(t)
        key = str(frame.reference.frame_id)
        sign = None
        for item in self._containing(t):
            for candidate in item.candidates:
                if candidate.frame_id == key:
                    sign = sign or signature(frame)
                    candidate.signature, candidate.t = sign, t

    def observation(self, observation: TrackObservation) -> None:
        box = observation.bbox
        centre = [round(box.x + box.width / 2, 5), round(box.y + box.height / 2, 5)]
        track = str(observation.track_id)
        frame_key = str(observation.frame_id)
        new = observation.track_id not in self.seen_tracks
        self.seen_tracks.add(observation.track_id)
        for item in self._containing(observation.t):
            if new:
                _add(item.reasons, "new_track")
                self._prioritize_around(item, observation.t, 1)
            span = item.motion.setdefault(track, centre + centre)
            span[2], span[3] = centre
            for candidate in item.candidates:
                if candidate.frame_id == frame_key:
                    candidate.tracks[track] = centre

    def track_ended(self, track_id: int, last_t: float) -> None:
        """An object left or disappeared after its last observation at ``last_t``."""
        for item in self._containing(last_t):
            _add(item.reasons, "object_change")
            self._prioritize_around(item, last_t, 2)

    def events(self, events: Sequence[Event]) -> None:
        for event in events:
            kind = event.event_type.value
            for item in self._containing(event.t, event.t_end):
                _add(item.events, str(event.event_id))
                if kind in CROSSINGS:
                    _add(item.reasons, "line_crossing")
                    self._prioritize_around(item, event.t, 0)
                elif kind in ZONE_CHANGES:
                    _add(item.reasons, "zone_change")
                    self._prioritize_around(item, event.t, 0)
                elif kind in STAYS:
                    _add(item.reasons, "dwell")

    def ongoing_stays(self, spans: Sequence[tuple[float, float]]) -> None:
        """Stays already longer than their minimum, still open at the stream position."""
        for t_start, t_now in spans:
            for item in self._containing(t_start, t_now):
                _add(item.reasons, "dwell")

    def _prioritize_around(self, item: _Pending, t: float, priority: int) -> None:
        """Mark the candidates just before and just after ``t`` (a single still proves no move)."""
        timed = sorted((c for c in item.candidates if c.t >= 0), key=lambda c: (c.t, c.frame_id))
        times = [c.t for c in timed]
        position = bisect.bisect_left(times, t)
        for index in (position - 1, position):
            if 0 <= index < len(timed):
                key = timed[index].frame_id
                item.priority[key] = min(item.priority.get(key, 9), priority)

    # --- Finalization --------------------------------------------------------------------

    def advance(self, t: float) -> list[tuple[Chunk, FrameSelection]]:
        """Finalize chunks that end at least `finalize_lag_seconds` before ``t``."""
        lag = self.settings.finalize_lag_seconds
        ready = [i for i in sorted(self.pending) if self.chunks[i].t_end + lag <= t]
        return [self._finalize(index) for index in ready]

    def finish(self) -> list[tuple[Chunk, FrameSelection]]:
        self._open_until(float("inf"))
        return [self._finalize(index) for index in sorted(self.pending)]

    def _finalize(self, index: int) -> tuple[Chunk, FrameSelection]:
        item = self.pending.pop(index)
        settings = self.settings
        chunk = Chunk.model_validate({**item.chunk, "boundary_status": "final"}).model_copy(
            update={"producer_version": PRODUCER}
        )
        candidates = sorted(
            (c for c in item.candidates if c.t >= 0), key=lambda c: (c.t, c.frame_id)
        )
        if not candidates:
            # No decoded candidate (CV frames sparser than the keyframe grid): keep the plan.
            candidates = [_Candidate(str(f), chunk.t_start) for f in chunk.candidate_frame_ids]
        reasons = list(item.reasons)
        for x0, y0, x1, y1 in item.motion.values():
            if abs(x1 - x0) + abs(y1 - y0) >= settings.motion_threshold:
                _add(reasons, "motion")
                break
        # Scene change between consecutive candidates, including across the chunk boundary.
        previous = self.previous_signature
        for candidate in candidates:
            change = difference(previous, candidate.signature)
            if change is not None and change >= settings.scene_change_threshold:
                _add(reasons, "scene_change")
                item.priority[candidate.frame_id] = min(item.priority.get(candidate.frame_id, 9), 3)
            previous = candidate.signature if candidate.signature is not None else previous

        active = any(reason in ACTIVE_REASONS for reason in reasons)
        uncertain = not active and "scene_change" in reasons
        if (
            not active
            and not uncertain
            and chunk.t_start - self.last_check_t >= settings.fallback_interval_seconds
        ):
            _add(reasons, "fallback_check")
            uncertain = True
        status = "active" if active else "uncertain" if uncertain else "static"

        distinct = self._distinct(candidates)
        if status == "static":
            middle = candidates[len(candidates) // 2]
            visual = [middle]
            vlm: list[_Candidate] = []
            skip = "equivalent_view" if "dwell" in reasons or middle.tracks else "unchanged_scene"
        else:
            visual = distinct
            vlm = self._vlm_frames(item, candidates, distinct)
            skip = None
            self.last_check_t = chunk.t_end
        self.previous_signature = candidates[-1].signature or self.previous_signature
        self.last_finalized = index
        selection = FrameSelection(
            producer_version=PRODUCER,
            video_id=chunk.video_id,
            camera_id=chunk.camera_id,
            index_revision_id=chunk.index_revision_id,
            chunk_id=chunk.chunk_id,
            activity_status=status,
            activity_reasons=[r for r in _ORDER if r in reasons],
            visual_frame_ids=[UUID(c.frame_id) for c in visual],
            vlm_frame_ids=[UUID(c.frame_id) for c in vlm],
            event_ids=[UUID(e) for e in item.events],
            redundant_frames_removed=len(candidates) - len(visual),
            caption_skip_reason=skip,
        )
        return chunk, selection

    def _distinct(self, candidates: list[_Candidate]) -> list[_Candidate]:
        """Drop a candidate equivalent to the last kept one: same tracks, similar image."""
        kept = [candidates[0]]
        for candidate in candidates[1:]:
            last = kept[-1]
            change = difference(last.signature, candidate.signature)
            same_tracks = set(candidate.tracks) == set(last.tracks)
            moved = any(
                abs(candidate.tracks[t][0] - last.tracks[t][0])
                + abs(candidate.tracks[t][1] - last.tracks[t][1])
                >= self.settings.motion_threshold
                for t in candidate.tracks
                if t in last.tracks
            )
            if (
                not same_tracks
                or moved
                or change is None
                or change >= self.settings.redundancy_threshold
            ):
                kept.append(candidate)
        return kept

    def _vlm_frames(
        self, item: _Pending, candidates: list[_Candidate], distinct: list[_Candidate]
    ) -> list[_Candidate]:
        ranked = sorted(
            distinct,
            key=lambda c: (item.priority.get(c.frame_id, 9), c.t),
        )
        chosen = {c.frame_id for c in ranked[: self.settings.max_vlm_frames]}
        # Prioritized frames dropped as redundant still win their place over plain ones.
        for frame_id, _ in sorted(item.priority.items(), key=lambda kv: kv[1]):
            if len(chosen) >= self.settings.max_vlm_frames:
                break
            if any(c.frame_id == frame_id for c in candidates):
                chosen.add(frame_id)
        return [c for c in candidates if c.frame_id in chosen]


_ORDER = (
    "new_track",
    "line_crossing",
    "zone_change",
    "motion",
    "object_change",
    "scene_change",
    "fallback_check",
    "dwell",
)


def _add(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)
