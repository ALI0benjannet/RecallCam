"""P09 structured events from P08 trajectories and the job's P07 camera configuration.

Events (P01 `Event`):

- ENTRY / EXIT: a track's ground point crosses a configured line segment. Hysteresis: a side
  only counts once the point is `line_margin` away from the line, so jitter on the line
  never produces repeated crossings. The direction follows the P07 `entry_direction` rule.
- ZONE_ENTER / ZONE_EXIT: the ground point changes zone membership for
  `zone_confirm_frames` consecutive observations. A track first seen inside a zone starts
  inside without an event: its entry was not observed.
- DWELL: a stay of at least `dwell_seconds` in a zone, from the confirmed entry (or first
  observation) to the exit or the end of the track.
- STOP: a vehicle whose centre stays within `stop_drift` box heights of its anchor for at
  least `stop_seconds`.
- LOITERING: a person whose centre stays within `loiter_radius` of an anchor for at least
  `loiter_seconds`.

Duration events are emitted when they end. Thresholds are initial values to evaluate, not
values prescribed by the specification. The state is JSON so a resumed job continues
exactly; event IDs are UUIDv5 of the revision, configuration, type, track, geometry item and
start instant, so replays never duplicate events.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.camera_configuration import crossing, line_side, point_in_zone
from recallcam_shared.contracts.enums import EventType, ObjectClass
from recallcam_shared.contracts.perception import CameraConfiguration, Event, Point
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_worker.timeline import observation_end, recording_bound

PRODUCER = "p09-events/0.2"
STATE_VERSION = 2
VEHICLES = frozenset(
    {ObjectClass.CAR.value, ObjectClass.MOTORCYCLE.value, ObjectClass.BICYCLE.value}
)


@dataclass(frozen=True)
class EventSettings:
    line_margin: float = 0.01  # normalized distance from the line before a side counts
    zone_confirm_frames: int = 2
    dwell_seconds: float = 30.0
    stop_seconds: float = 10.0
    stop_drift: float = 0.15  # in box heights
    loiter_seconds: float = 120.0
    loiter_radius: float = 0.08  # normalized frame units

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ChunkWindow:
    chunk_id: str
    t_start: float
    t_end: float


@dataclass
class _Window:
    """A stationary or in-zone interval being measured."""

    t: float
    t_abs: str
    last_t: float
    anchor: list[float] = field(default_factory=list)
    score_sum: float = 0.0
    samples: int = 0


@dataclass
class _TrackState:
    object_class: str
    last_t: float = 0.0
    lines: dict[str, list] = field(default_factory=dict)  # line → [side, x, y]
    zones: dict[str, dict] = field(default_factory=dict)  # zone → inside/streak/window
    stop: dict | None = None
    loiter: dict | None = None


def ground_point(observation: TrackObservation) -> Point:
    box = observation.bbox
    return Point(x=min(1.0, box.x + box.width / 2), y=min(1.0, box.y + box.height))


def _distance_to_line(start: Point, end: Point, point: Point) -> float:
    length = math.hypot(end.x - start.x, end.y - start.y)
    cross = (end.x - start.x) * (point.y - start.y) - (end.y - start.y) * (point.x - start.x)
    return abs(cross) / length if length else 0.0


class EventExtractor:
    def __init__(
        self,
        *,
        camera: CameraConfiguration,
        chunks: Sequence[ChunkWindow],
        cv_fps: float,
        recording_end: float,
        settings: EventSettings | None = None,
        state: dict[str, Any] | None = None,
    ):
        self.recording_end = recording_bound(recording_end)
        self.camera = camera
        self.chunks = sorted(chunks, key=lambda chunk: chunk.t_start)
        self.period = 1 / cv_fps
        self.settings = settings or EventSettings()
        self.tracks: dict[int, _TrackState] = {}
        if state is not None:
            self._restore(state)

    # --- State ---------------------------------------------------------------------------

    def to_state(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "settings": self.settings.as_dict(),
            "recording_end": self.recording_end,
            "cv_fps": 1 / self.period,
            "configuration_id": str(self.camera.configuration_id),
            "tracks": {str(k): asdict(v) for k, v in self.tracks.items()},
        }

    def _restore(self, state: dict[str, Any]) -> None:
        if state.get("version") != STATE_VERSION:
            raise ValueError("Unsupported event checkpoint version.")
        if state["recording_end"] != self.recording_end or state["cv_fps"] != 1 / self.period:
            raise ValueError("The event recording timeline or sampling rate changed.")
        if state["settings"] != self.settings.as_dict() or state["configuration_id"] != str(
            self.camera.configuration_id
        ):
            raise ValueError("Event settings or camera configuration changed since the checkpoint.")
        self.tracks = {int(k): _TrackState(**v) for k, v in state["tracks"].items()}

    # --- Input ---------------------------------------------------------------------------

    def observe(
        self, observation: TrackObservation, object_class: str, confidence: float
    ) -> list[Event]:
        """Feed one confirmed observation; observations of a track must be in time order."""
        if not 0 <= observation.t < self.recording_end:
            raise ValueError("An event observation lies outside the recording timeline.")
        track = self.tracks.get(observation.track_id)
        if track is None:
            track = self.tracks[observation.track_id] = _TrackState(object_class)
        elif observation.t <= track.last_t:
            raise ValueError("Observations of a track must arrive in time order.")
        track.last_t = observation.t
        events: list[Event] = []
        point = ground_point(observation)
        self._lines(observation, track, point, confidence, events)
        self._zones(observation, track, point, confidence, events)
        box = observation.bbox
        centre = [box.x + box.width / 2, box.y + box.height / 2]
        if object_class in VEHICLES:
            track.stop = self._stationary(
                observation, track.stop, centre, self.settings.stop_drift * box.height,
                self.settings.stop_seconds, EventType.STOP, confidence, events,
            )  # fmt: skip
        elif object_class == ObjectClass.PERSON.value:
            track.loiter = self._stationary(
                observation, track.loiter, centre, self.settings.loiter_radius,
                self.settings.loiter_seconds, EventType.LOITERING, confidence, events,
            )  # fmt: skip
        return events

    def end(self, track_id: int, video_id: UUID, camera_id: UUID, revision: UUID) -> list[Event]:
        """The track ended: close open dwell, stop and loitering intervals."""
        track = self.tracks.pop(track_id, None)
        if track is None:
            return []
        scope = (video_id, camera_id, revision)
        events = []
        for zone_id, zone in track.zones.items():
            if zone["inside"] and zone["window"]:
                self._close(
                    scope,
                    track_id,
                    EventType.DWELL,
                    _Window(**zone["window"]),
                    events,
                    zone_id=zone_id,
                )
        for kind, window in ((EventType.STOP, track.stop), (EventType.LOITERING, track.loiter)):
            if window:
                self._close(scope, track_id, kind, _Window(**window), events)
        return events

    def ongoing(self, t_now: float) -> list[tuple[float, float]]:
        """Open stays already at least their minimum long: (start, ``t_now``) spans for P09
        selection. They become events only when they end."""
        spans = []
        for track in self.tracks.values():
            windows = [(EventType.DWELL, z["window"]) for z in track.zones.values() if z["inside"]]
            windows += [(EventType.STOP, track.stop), (EventType.LOITERING, track.loiter)]
            for kind, window in windows:
                if window and t_now - window["t"] >= self._minimum(kind):
                    spans.append((window["t"], t_now))
        return sorted(spans)

    # --- Rules ---------------------------------------------------------------------------

    def _lines(self, obs, track, point, confidence, events) -> None:
        margin = self.settings.line_margin
        for line in self.camera.lines:
            if _distance_to_line(line.start, line.end, point) < margin:
                continue  # too close to the line to know the side
            side = line_side(line.start, line.end, point)
            key = str(line.line_id)
            anchor = track.lines.get(key)
            if anchor and anchor[0] != side:
                before = Point(x=anchor[1], y=anchor[2])
                kind = crossing(line, before, point)
                if kind is not None:
                    event_type = EventType.ENTRY if kind == "entry" else EventType.EXIT
                    events.append(self._event(obs, event_type, confidence, line_id=line.line_id))
            track.lines[key] = [side, point.x, point.y]

    def _zones(self, obs, track, point, confidence, events) -> None:
        confirm = self.settings.zone_confirm_frames
        for zone in self.camera.zones:
            key = str(zone.zone_id)
            inside = point_in_zone(zone, point)
            state = track.zones.get(key)
            if state is None:
                # First sighting: membership is known, but no entry was observed.
                window = asdict(self._window(obs, confidence)) if inside else None
                track.zones[key] = {
                    "inside": inside,
                    "streak": 0,
                    "window": window,
                    "pending": None,
                }
                continue
            if inside == state["inside"]:
                state["streak"], state["pending"] = 0, None
                if inside and state["window"]:
                    self._extend(state["window"], obs, confidence)
                continue
            state["streak"] += 1
            if state["pending"] is None:
                state["pending"] = {"t": obs.t, "t_abs": obs.t_abs.isoformat()}
            if state["streak"] < confirm:
                continue
            # Confirmed change, dated at its first observation.
            changed_at = state["pending"]
            event_type = EventType.ZONE_ENTER if inside else EventType.ZONE_EXIT
            events.append(
                self._event(obs, event_type, confidence, zone_id=zone.zone_id, at=changed_at)
            )
            scope = (obs.video_id, obs.camera_id, obs.index_revision_id)
            if inside:
                window = self._window(obs, confidence)
                window.t, window.t_abs = changed_at["t"], changed_at["t_abs"]
                state["window"] = asdict(window)
            elif state["window"]:
                closed = _Window(**state["window"])
                closed.last_t = changed_at["t"] - self.period
                self._close(
                    scope, obs.track_id, EventType.DWELL, closed, events, zone_id=zone.zone_id
                )
                state["window"] = None
            state["inside"], state["streak"], state["pending"] = inside, 0, None

    def _stationary(self, obs, window, centre, tolerance, minimum, kind, confidence, events):
        """Return the updated window; emit the event when a long enough interval ends."""
        if window is not None:
            anchor = window["anchor"]
            if math.hypot(centre[0] - anchor[0], centre[1] - anchor[1]) <= tolerance:
                self._extend(window, obs, confidence)
                return window
            scope = (obs.video_id, obs.camera_id, obs.index_revision_id)
            self._close(scope, obs.track_id, kind, _Window(**window), events, minimum=minimum)
        fresh = self._window(obs, confidence)
        fresh.anchor = centre
        return asdict(fresh)

    # --- Records -------------------------------------------------------------------------

    def _window(self, obs: TrackObservation, confidence: float) -> _Window:
        return _Window(obs.t, obs.t_abs.isoformat(), obs.t, [], confidence, 1)

    @staticmethod
    def _extend(window: dict, obs: TrackObservation, confidence: float) -> None:
        window["last_t"] = obs.t
        window["score_sum"] += confidence
        window["samples"] += 1

    def _minimum(self, kind: EventType) -> float:
        return {
            EventType.DWELL: self.settings.dwell_seconds,
            EventType.STOP: self.settings.stop_seconds,
            EventType.LOITERING: self.settings.loiter_seconds,
        }[kind]

    def _close(self, scope, track_id, kind, window: _Window, events, *, zone_id=None, minimum=None):
        t_end = observation_end(window.last_t, self.period, self.recording_end)
        if t_end - window.t < (minimum if minimum is not None else self._minimum(kind)):
            return
        start_abs = datetime.fromisoformat(window.t_abs)
        video_id, camera_id, revision = scope
        events.append(
            self._record(
                video_id, camera_id, revision, track_id, kind,
                t=window.t, t_abs=start_abs,
                t_end=t_end, t_end_abs=start_abs + timedelta(seconds=t_end - window.t),
                confidence=window.score_sum / max(1, window.samples), zone_id=zone_id,
            )
        )  # fmt: skip

    def _event(self, obs, event_type, confidence, *, line_id=None, zone_id=None, at=None) -> Event:
        t = at["t"] if at else obs.t
        t_abs = datetime.fromisoformat(at["t_abs"]) if at else obs.t_abs
        return self._record(
            obs.video_id, obs.camera_id, obs.index_revision_id, obs.track_id, event_type,
            t=t, t_abs=t_abs, confidence=confidence, line_id=line_id, zone_id=zone_id,
        )  # fmt: skip

    def _chunk_ids(self, t: float, t_end: float | None) -> list[str]:
        if t_end is None:
            ids = [c.chunk_id for c in self.chunks if c.t_start <= t < c.t_end]
        else:
            ids = [c.chunk_id for c in self.chunks if c.t_start < t_end and t < c.t_end]
        if not ids and self.chunks:
            # A time after the last chunk's end (rounding at the recording end) uses that chunk.
            ids = [min(self.chunks, key=lambda c: abs(c.t_end - t)).chunk_id]
        return ids

    def _record(
        self, video_id, camera_id, revision, track_id, event_type, *, t, t_abs, confidence,
        t_end=None, t_end_abs=None, line_id=None, zone_id=None,
    ) -> Event:  # fmt: skip
        item = line_id or zone_id or ""
        name = (
            f"recallcam:p09:{revision}:{self.camera.configuration_id}:{event_type.value}"
            f":{track_id}:{item}:{round(t * 1000)}"
        )
        return Event(
            producer_version=PRODUCER,
            video_id=video_id,
            camera_id=camera_id,
            index_revision_id=revision,
            event_id=uuid5(NAMESPACE_URL, name),
            event_type=event_type,
            track_id=track_id,
            t=round(t, 6),
            t_abs=t_abs,
            t_end=round(t_end, 6) if t_end is not None else None,
            t_end_abs=t_end_abs,
            confidence=round(min(1.0, max(0.0, confidence)), 6),
            chunk_ids=self._chunk_ids(t, t_end),
            configuration_id=self.camera.configuration_id,
            line_id=line_id,
            zone_id=zone_id,
        )
