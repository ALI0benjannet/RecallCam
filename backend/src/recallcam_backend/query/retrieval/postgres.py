"""R03 PostgreSQL event store over the P09 `events` and P08 `tracks` tables.

It implements the `EventStore` port with the same rules as the fixture store, so fixture
and live results agree:

- scope: camera, published revision and the event's own time `t_abs` (end exclusive);
- event types: any of the requested types;
- subjects: the event's track must match one subject under `matching.subject_matches`
  (every requested colour and carried object; an unset colour never matches). SQL narrows
  candidates on class and colour columns; carried objects, which live in the track's
  JSON record, are checked in Python with the shared function;
- counts: distinct `event_id`s, so events cited by overlapping chunks count once;
- named lines and zones: resolved to IDs from the scope cameras' P07 configurations
  (`camera_configurations.geometry`), then filtered on `line_id` / `zone_id`; track,
  confidence and duration filters run in SQL, with the same rules as `matching`.

PostgreSQL has no chunk table yet (P06 keeps chunks in object-storage manifests). Without
a `chunk_lookup`, a match shows the event's own span with a margin and cites every chunk
of the event. With a lookup, events are grouped by the chunk that contains their instant,
as in the fixture store, so they fuse with dense hits of the same chunk (R05).
"""

from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, distinct, false, func, or_, select, tuple_
from sqlalchemy.orm import Session

from recallcam_backend.query.retrieval.matching import (
    area_ids,
    find_sequences,
    group_key,
    named_areas,
    subject_matches,
    track_filters_match,
    track_key,
)
from recallcam_backend.query.retrieval.models import SearchScope
from recallcam_backend.query.retrieval.ports import (
    EventMatch,
    EventQuery,
    NamedArea,
    SequenceMatch,
    SequenceQuery,
    StoredConfiguration,
    TrackMatch,
    TrackQuery,
    TrackRef,
    TrackTimeline,
)
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import SubjectFilter
from recallcam_shared.database.models import CameraConfiguration, EventRecord, TrackRecord

ChunkLookup = Callable[[UUID, UUID, str], IndexPayload | None]  # video, revision, chunk id
SessionFactory = Callable[[], AbstractContextManager[Session]]
MARGIN_SECONDS = 5.0


@dataclass
class PostgresEventStore:
    sessions: SessionFactory
    chunk_lookup: ChunkLookup | None = None
    margin_seconds: float = MARGIN_SECONDS

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        if scope.empty:
            return 0
        if not query.subjects:  # no track check needed: count in SQL
            with self.sessions() as session:
                statement = _filtered(
                    select(func.count(distinct(EventRecord.event_id))),
                    query,
                    scope,
                    self._resolved(session, query, scope),
                )
                return int(session.scalar(statement) or 0)
        return len({event.event_id for event in self._matching(query, scope)})

    def count_tracks(self, query: EventQuery, scope: SearchScope) -> int:
        if scope.empty:
            return 0
        return len({(e.camera_id, e.video_id, e.track_id) for e in self._matching(query, scope)})

    def count_by(
        self, query: EventQuery, scope: SearchScope, by: str, timezone: str
    ) -> dict[str, int]:
        if scope.empty:
            return {}
        groups: dict[str, set] = defaultdict(set)
        for event in self._matching(query, scope):
            groups[group_key(event, by, timezone)].add(event.event_id)
        return {key: len(events) for key, events in sorted(groups.items())}

    def areas(self, scope: SearchScope) -> list[NamedArea]:
        if not scope.camera_ids:
            return []
        latest: dict[UUID, StoredConfiguration] = {}
        with self.sessions() as session:
            for config in self._configurations(session, scope):
                current = latest.get(config.camera_id)
                if current is None or config.version > current.version:
                    latest[config.camera_id] = config
        return named_areas(latest.values())

    def sequences(
        self, query: SequenceQuery, scope: SearchScope, limit: int
    ) -> list[SequenceMatch]:
        """Each step is a bounded SQL event query; ordering runs in `matching.find_sequences`."""
        if scope.empty or limit <= 0:
            return []
        steps = [list(self._matching(step, scope)) for step in query.steps]
        return find_sequences(query, steps, limit)

    def _configurations(self, session: Session, scope: SearchScope) -> list[StoredConfiguration]:
        rows = session.execute(
            select(
                CameraConfiguration.configuration_id,
                CameraConfiguration.camera_id,
                CameraConfiguration.version,
                CameraConfiguration.geometry,
            ).where(CameraConfiguration.camera_id.in_(scope.camera_ids))
        ).all()
        return [StoredConfiguration(*row) for row in rows]

    def _resolved(self, session: Session, query: EventQuery, scope: SearchScope):
        if not (query.line_names or query.zone_names):
            return None, None
        geometries = [c.geometry for c in self._configurations(session, scope)]
        lines = area_ids(geometries, "line", query.line_names) if query.line_names else None
        zones = area_ids(geometries, "zone", query.zone_names) if query.zone_names else None
        return lines, zones

    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        if scope.empty or limit <= 0:
            return []
        if self.chunk_lookup is None:
            matches = [self._own_span(event) for event in self._matching(query, scope)]
        else:
            matches = self._by_chunk(self._matching(query, scope))
        return sorted(matches, key=lambda m: m.window.t_start_abs)[:limit]

    def _matching(self, query: EventQuery, scope: SearchScope) -> Iterator[Event]:
        with self.sessions() as session:
            resolved = self._resolved(session, query, scope)
        statement = _filtered(
            select(EventRecord.record, TrackRecord.record).outerjoin(
                TrackRecord,
                and_(
                    TrackRecord.index_revision_id == EventRecord.index_revision_id,
                    TrackRecord.video_id == EventRecord.video_id,
                    TrackRecord.track_id == EventRecord.track_id,
                ),
            ),
            query,
            scope,
            resolved,
        )
        if query.subjects:
            statement = statement.where(or_(*(_track_columns(s) for s in query.subjects)))
        statement = statement.order_by(EventRecord.t_abs, EventRecord.event_id)
        with self.sessions() as session:
            rows = session.execute(statement).all()
        for event_record, track_record in rows:
            event = Event.model_validate(event_record)
            if query.subjects:
                track = Track.model_validate(track_record) if track_record else None
                if track is None or not any(subject_matches(s, track) for s in query.subjects):
                    continue
            yield event

    def _own_span(self, event: Event) -> EventMatch:
        start = max(0.0, event.t - self.margin_seconds)
        end = (event.t_end if event.t_end is not None else event.t) + self.margin_seconds
        start_abs = event.t_abs - timedelta(seconds=event.t - start)
        return EventMatch(
            video_id=event.video_id,
            camera_id=event.camera_id,
            index_revision_id=event.index_revision_id,
            chunk_ids=tuple(event.chunk_ids),
            window=TimeRange(
                t_start=start,
                t_end=end,
                t_start_abs=start_abs,
                t_end_abs=start_abs + timedelta(seconds=end - start),
            ),
            event_ids=(event.event_id,),
            confidence=event.confidence,
        )

    def _by_chunk(self, events: Iterator[Event]) -> list[EventMatch]:
        grouped: dict[str, list[Event]] = defaultdict(list)
        payloads: dict[str, IndexPayload] = {}
        own: list[EventMatch] = []
        for event in events:
            chunk = self._home_chunk(event)
            if chunk is None:  # boundaries unknown for this event: keep it, on its own span
                own.append(self._own_span(event))
                continue
            grouped[chunk.chunk_id].append(event)
            payloads[chunk.chunk_id] = chunk
        return own + [
            EventMatch.for_chunk(
                payloads[chunk_id],
                event_ids=tuple(dict.fromkeys(e.event_id for e in grouped_events)),
                confidence=max(e.confidence for e in grouped_events),
            )
            for chunk_id, grouped_events in grouped.items()
        ]

    def _home_chunk(self, event: Event) -> IndexPayload | None:
        chunks = [
            self.chunk_lookup(event.video_id, event.index_revision_id, chunk_id)
            for chunk_id in event.chunk_ids
        ]
        chunks = [c for c in chunks if c is not None]
        for chunk in chunks:
            if chunk.t_start <= event.t < chunk.t_end:
                return chunk
        return chunks[0] if chunks else None


@dataclass
class PostgresTrackStore:
    """R03 track search over the P08 `tracks` table, with the fixture store's rules.

    SQL narrows on scope, class and colour columns, confidence and duration; carried objects
    (in the JSON record) are checked in Python with `matching.track_filters_match`. Evidence
    events come from the `events` table, within the scope window.
    """

    sessions: SessionFactory

    def _matching(self, query: TrackQuery, scope: SearchScope) -> list[Track]:
        if scope.empty:
            return []
        statement = select(TrackRecord.record).where(
            TrackRecord.camera_id.in_(scope.camera_ids),
            TrackRecord.index_revision_id.in_(scope.revision_ids),
        )
        if scope.t_end_abs is not None:
            statement = statement.where(TrackRecord.t_start_abs < scope.t_end_abs)
        if scope.t_start_abs is not None:
            statement = statement.where(TrackRecord.t_end_abs > scope.t_start_abs)
        if query.subjects:
            statement = statement.where(or_(*(_track_columns(s) for s in query.subjects)))
        if query.min_confidence is not None:
            statement = statement.where(TrackRecord.confidence >= query.min_confidence)
        with self.sessions() as session:
            rows = session.scalars(statement).all()
        tracks = [Track.model_validate(row) for row in rows]
        return sorted((t for t in tracks if track_filters_match(t, query)), key=track_key)

    def _events_of(self, tracks: list[Track], scope: SearchScope) -> dict[tuple, list[Event]]:
        found: dict[tuple, list[Event]] = defaultdict(list)
        if not tracks:
            return found
        keys = [(t.index_revision_id, t.video_id, t.track_id) for t in tracks]
        statement = select(EventRecord.record).where(
            tuple_(EventRecord.index_revision_id, EventRecord.video_id, EventRecord.track_id).in_(
                keys
            )
        )
        if scope.t_start_abs is not None:
            statement = statement.where(EventRecord.t_abs >= scope.t_start_abs)
        if scope.t_end_abs is not None:
            statement = statement.where(EventRecord.t_abs < scope.t_end_abs)
        statement = statement.order_by(EventRecord.t_abs, EventRecord.event_id)
        with self.sessions() as session:
            for row in session.scalars(statement).all():
                event = Event.model_validate(row)
                found[(event.index_revision_id, event.video_id, event.track_id)].append(event)
        return found

    def search(self, query: TrackQuery, scope: SearchScope, limit: int) -> list[TrackMatch]:
        tracks = self._matching(query, scope)[: max(limit, 0)]
        events = self._events_of(tracks, scope)
        matches = []
        for track in tracks:
            own = events[(track.index_revision_id, track.video_id, track.track_id)]
            matches.append(
                TrackMatch(
                    track,
                    tuple(e.event_id for e in own),
                    tuple(dict.fromkeys(c for e in own for c in e.chunk_ids)),
                )
            )
        return matches

    def count(self, query: TrackQuery, scope: SearchScope) -> int:
        return len(self._matching(query, scope))

    def get(self, ref: TrackRef, scope: SearchScope) -> TrackTimeline | None:
        if scope.empty:
            return None
        statement = select(TrackRecord.record).where(
            TrackRecord.video_id == ref.video_id,
            TrackRecord.track_id == ref.track_id,
            TrackRecord.camera_id.in_(scope.camera_ids),
            TrackRecord.index_revision_id.in_(scope.revision_ids),
        )
        if scope.t_end_abs is not None:
            statement = statement.where(TrackRecord.t_start_abs < scope.t_end_abs)
        if scope.t_start_abs is not None:
            statement = statement.where(TrackRecord.t_end_abs > scope.t_start_abs)
        with self.sessions() as session:
            row = session.scalars(
                statement.order_by(TrackRecord.index_revision_id).limit(1)
            ).first()
        if row is None:
            return None
        track = Track.model_validate(row)
        events = self._events_of([track], scope)
        return TrackTimeline(
            track, tuple(events[(track.index_revision_id, track.video_id, track.track_id)])
        )


def _filtered(statement, query: EventQuery, scope: SearchScope, resolved=None):
    lines, zones = resolved or (None, None)
    statement = statement.where(
        EventRecord.camera_id.in_(scope.camera_ids),
        EventRecord.index_revision_id.in_(scope.revision_ids),
    )
    if scope.t_start_abs is not None:
        statement = statement.where(EventRecord.t_abs >= scope.t_start_abs)
    if scope.t_end_abs is not None:
        statement = statement.where(EventRecord.t_abs < scope.t_end_abs)
    if query.event_types:
        statement = statement.where(
            EventRecord.event_type.in_([t.value for t in query.event_types])
        )
    if lines is not None:  # a name that matches nothing matches no event
        statement = statement.where(EventRecord.line_id.in_(lines) if lines else false())
    if zones is not None:
        statement = statement.where(EventRecord.zone_id.in_(zones) if zones else false())
    if query.tracks:
        statement = statement.where(
            or_(
                *(
                    and_(EventRecord.video_id == ref.video_id, EventRecord.track_id == ref.track_id)
                    for ref in query.tracks
                )
            )
        )
    if query.min_confidence is not None:
        statement = statement.where(EventRecord.confidence >= query.min_confidence)
    if query.min_duration_seconds is not None:
        statement = statement.where(
            EventRecord.t_end_abs.is_not(None),
            EventRecord.t_end_abs - EventRecord.t_abs
            >= timedelta(seconds=query.min_duration_seconds),
        )
    return statement


def _track_columns(subject: SubjectFilter):
    """SQL pre-filter on indexed columns; carried objects are checked in Python."""
    conditions = [TrackRecord.object_class == subject.object_class.value]
    for name in ("upper_colour", "lower_colour", "colour"):
        wanted = getattr(subject, name)
        if wanted is not None:
            conditions.append(getattr(TrackRecord, name) == wanted.value)
    return and_(*conditions)
