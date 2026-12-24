"""Interfaces R03 needs from P10/P13 (encoders, vector and lexical indexes) and P09 (events).

Real adapters (Qdrant, the lexical index and PostgreSQL event queries) implement
these protocols once the producers publish them. Until then only the in-memory
fixture implementations exist.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from recallcam_backend.query.retrieval.models import PayloadFilter, SearchScope
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import SubjectFilter


class TextEncoder(Protocol):
    """Query-side encoder. Must share the embedding space of the indexed vectors."""

    embedding_space: str

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class VectorIndex(Protocol):
    def search(
        self, collection: str, vector: list[float], flt: PayloadFilter, limit: int
    ) -> list[tuple[IndexPayload, float]]:
        """Return payloads by descending similarity, scope filters applied."""

    def embedding_space(self, collection: str) -> str: ...


class LexicalIndex(Protocol):
    def search(
        self, text: str, flt: PayloadFilter, limit: int
    ) -> list[tuple[IndexPayload, float]]: ...


@dataclass(frozen=True)
class TrackRef:
    """One P08 track. Track numbers restart in every recording, so the video is part of it."""

    video_id: UUID
    track_id: int


@dataclass(frozen=True)
class EventQuery:
    """Filters over P09 events. Every filter left empty or None does not restrict.

    `line_names` and `zone_names` are the names an administrator gave in the camera's P07
    configuration, matched case-insensitively against the configuration each event was
    computed with. `min_duration_seconds` keeps only events with an end (STOP, DWELL,
    LOITERING) lasting at least that long.
    """

    event_types: tuple[EventType, ...] = ()
    subjects: tuple[SubjectFilter, ...] = ()
    line_names: tuple[str, ...] = ()
    zone_names: tuple[str, ...] = ()
    tracks: tuple[TrackRef, ...] = ()
    min_duration_seconds: float | None = None
    min_confidence: float | None = None


@dataclass(frozen=True)
class StoredConfiguration:
    """A P07 camera configuration version: `geometry` is `{"lines": [...], "zones": [...]}`."""

    configuration_id: UUID
    camera_id: UUID
    version: int
    geometry: dict


@dataclass(frozen=True)
class NamedArea:
    """A named line or zone of a camera's latest configuration."""

    camera_id: UUID
    kind: str  # "line" or "zone"
    area_id: UUID
    name: str


@dataclass(frozen=True)
class EventMatch:
    """Matched events and the clip that shows them.

    The window is the chunk that holds the events when chunk boundaries are known (fixture
    store, or a chunk lookup), otherwise the events' own span with a margin. `chunk_ids` are
    the chunks cited for that window.
    """

    video_id: UUID
    camera_id: UUID
    index_revision_id: UUID
    chunk_ids: tuple[str, ...]
    window: TimeRange
    event_ids: tuple[UUID, ...]
    confidence: float

    @classmethod
    def for_chunk(
        cls, payload: IndexPayload, event_ids: tuple[UUID, ...], confidence: float
    ) -> "EventMatch":
        return cls(
            video_id=payload.video_id,
            camera_id=payload.camera_id,
            index_revision_id=payload.index_revision_id,
            chunk_ids=(payload.chunk_id,),
            window=TimeRange(
                t_start=payload.t_start,
                t_end=payload.t_end,
                t_start_abs=payload.t_start_abs,
                t_end_abs=payload.t_end_abs,
            ),
            event_ids=event_ids,
            confidence=confidence,
        )

    def allowed(self, scope: SearchScope) -> bool:
        return (
            self.camera_id in scope.camera_ids
            and self.index_revision_id in scope.revision_ids
            and (scope.t_end_abs is None or self.window.t_start_abs < scope.t_end_abs)
            and (scope.t_start_abs is None or self.window.t_end_abs > scope.t_start_abs)
        )


MAX_SEQUENCE_STEPS = 4
MAX_SEQUENCE_SECONDS = 24 * 3600


@dataclass(frozen=True)
class SequenceQuery:
    """Ordered events, e.g. ENTRY then DWELL within 10 minutes (`find_sequence`).

    Each step is an `EventQuery`. A match is one event per step, in time order (each at or
    after the previous one, all distinct), with the last at most `within_seconds` after the
    first. With `same_track` every event belongs to the same P08 track (same recording);
    otherwise only the camera must be the same: cross-camera following is Q5, not this.
    """

    steps: tuple[EventQuery, ...]
    within_seconds: float
    same_track: bool = True

    def __post_init__(self) -> None:
        if not 2 <= len(self.steps) <= MAX_SEQUENCE_STEPS:
            raise ValueError(f"A sequence has 2 to {MAX_SEQUENCE_STEPS} steps.")
        if not 0 < self.within_seconds <= MAX_SEQUENCE_SECONDS:
            raise ValueError("within_seconds must be positive and at most 24 hours.")


@dataclass(frozen=True)
class SequenceMatch:
    """One occurrence: the matched event of each step, in step order."""

    events: tuple[Event, ...]

    @property
    def camera_id(self) -> UUID:
        return self.events[0].camera_id


class EventStore(Protocol):
    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        """Chunk windows with matching events, earliest first."""

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        """Distinct matching events. Overlapping chunks never double-count."""

    def count_tracks(self, query: EventQuery, scope: SearchScope) -> int:
        """Distinct tracks with at least one matching event: different people or vehicles
        as P08 tracked them on each camera (the same person on two cameras counts twice)."""

    def count_by(
        self, query: EventQuery, scope: SearchScope, by: str, timezone: str
    ) -> dict[str, int]:
        """Distinct matching events per `camera` (camera ID), `event_type`, or `hour`
        (local `YYYY-MM-DD HH:00` in `timezone`). Groups with no event are absent."""

    def areas(self, scope: SearchScope) -> list[NamedArea]:
        """Named lines and zones of the latest configuration of each camera in scope."""

    def sequences(
        self, query: SequenceQuery, scope: SearchScope, limit: int
    ) -> list[SequenceMatch]:
        """Occurrences of the sequence, earliest first; see `matching.find_sequences`."""


@dataclass(frozen=True)
class TrackQuery:
    """Filters over P08 tracks. Every filter left empty or None does not restrict.

    A track matches when it matches one of `subjects` (same rules as event subjects: every
    requested colour and carried object; an unset colour never matches). The duration is
    the track's own span, from first to last observation.
    """

    subjects: tuple[SubjectFilter, ...] = ()
    min_duration_seconds: float | None = None
    min_confidence: float | None = None


@dataclass(frozen=True)
class TrackMatch:
    """A matching track and its evidence.

    `event_ids` and `chunk_ids` come from the track's P09 events in scope, earliest first:
    P08 tracks cite no chunks themselves, so a track with no event has no cited chunk yet,
    only its span.
    """

    track: Track
    event_ids: tuple[UUID, ...]
    chunk_ids: tuple[str, ...]

    @property
    def ref(self) -> TrackRef:
        return TrackRef(self.track.video_id, self.track.track_id)


@dataclass(frozen=True)
class TrackTimeline:
    """One track and its events in scope, earliest first."""

    track: Track
    events: tuple[Event, ...]


class TrackStore(Protocol):
    def search(self, query: TrackQuery, scope: SearchScope, limit: int) -> list[TrackMatch]:
        """Tracks whose span overlaps the scope window, earliest first."""

    def count(self, query: TrackQuery, scope: SearchScope) -> int:
        """Matching tracks: different people or vehicles as P08 tracked them on each camera."""

    def get(self, ref: TrackRef, scope: SearchScope) -> TrackTimeline | None:
        """The track in a published revision of an authorized camera, or None."""
