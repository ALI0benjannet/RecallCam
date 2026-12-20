"""R03 PostgreSQL event store over the P09 `events` and P08 `tracks` tables.

It implements the `EventStore` port with the same rules as the fixture store, so fixture
and live results agree:

- scope: camera, published revision and the event's own time `t_abs` (end exclusive);
- event types: any of the requested types;
- subjects: the event's track must match one subject under `matching.subject_matches`
  (every requested colour and carried object; an unset colour never matches). SQL narrows
  candidates on class and colour columns; carried objects, which live in the track's
  JSON record, are checked in Python with the shared function;
- counts: distinct `event_id`s, so events cited by overlapping chunks count once.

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

from sqlalchemy import and_, distinct, func, or_, select
from sqlalchemy.orm import Session

from recallcam_backend.query.retrieval.matching import subject_matches
from recallcam_backend.query.retrieval.models import SearchScope
from recallcam_backend.query.retrieval.ports import EventMatch, EventQuery
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import SubjectFilter
from recallcam_shared.database.models import EventRecord, TrackRecord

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
            statement = _filtered(select(func.count(distinct(EventRecord.event_id))), query, scope)
            with self.sessions() as session:
                return int(session.scalar(statement) or 0)
        return len({event.event_id for event in self._matching(query, scope)})

    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        if scope.empty or limit <= 0:
            return []
        if self.chunk_lookup is None:
            matches = [self._own_span(event) for event in self._matching(query, scope)]
        else:
            matches = self._by_chunk(self._matching(query, scope))
        return sorted(matches, key=lambda m: m.window.t_start_abs)[:limit]

    def _matching(self, query: EventQuery, scope: SearchScope) -> Iterator[Event]:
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


def _filtered(statement, query: EventQuery, scope: SearchScope):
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
    return statement


def _track_columns(subject: SubjectFilter):
    """SQL pre-filter on indexed columns; carried objects are checked in Python."""
    conditions = [TrackRecord.object_class == subject.object_class.value]
    for name in ("upper_colour", "lower_colour", "colour"):
        wanted = getattr(subject, name)
        if wanted is not None:
            conditions.append(getattr(TrackRecord, name) == wanted.value)
    return and_(*conditions)
