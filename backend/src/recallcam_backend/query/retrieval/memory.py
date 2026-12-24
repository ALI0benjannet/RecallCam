"""In-memory fixture implementations of the R03 ports. Never use them as benchmarks.

They let retrieval, fusion and the agent run before P09/P10/P13 deliver real
events, encoders and indexes. The hashing encoder has no semantic quality.
"""

import math
import re
import zlib
from collections import Counter, defaultdict
from uuid import UUID

from recallcam_backend.query.planner.time_resolution import normalize
from recallcam_backend.query.retrieval.matching import (
    area_ids,
    event_filters_match,
    event_in_scope_time,
    find_sequences,
    group_key,
    named_areas,
    subject_matches,
    track_filters_match,
    track_in_scope,
    track_key,
)
from recallcam_backend.query.retrieval.models import PayloadFilter, SearchScope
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
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", normalize(text))


class HashingEncoder:
    """Bag-of-words hashing vectors. Fixture only: shares words, not meaning."""

    def __init__(self, embedding_space: str = "fixture-hashing@0.1", dimensions: int = 256):
        self.embedding_space = embedding_space
        self.dimensions = dimensions

    def encode(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for token in tokens(text):
                vector[zlib.crc32(token.encode()) % self.dimensions] += 1.0
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            vectors.append([v / norm for v in vector])
        return vectors


class InMemoryVectorIndex:
    def __init__(self) -> None:
        self._spaces: dict[str, str] = {}
        self._points: dict[str, list[tuple[IndexPayload, list[float]]]] = defaultdict(list)

    def add(self, collection: str, space: str, payload: IndexPayload, vector: list[float]):
        if self._spaces.setdefault(collection, space) != space:
            raise ValueError("A collection holds one embedding space.")
        self._points[collection].append((payload, vector))

    def embedding_space(self, collection: str) -> str:
        return self._spaces[collection]

    def search(self, collection, vector, flt: PayloadFilter, limit):
        scored = [
            (payload, sum(a * b for a, b in zip(vector, point, strict=True)))
            for payload, point in self._points[collection]
            if flt.allows(payload)
        ]
        return sorted(scored, key=lambda item: item[1], reverse=True)[:limit]


class InMemoryBM25:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self._docs: list[tuple[IndexPayload, Counter, int]] = []
        self._df: Counter = Counter()

    def add(self, payload: IndexPayload, text: str) -> None:
        words = tokens(text)
        self._docs.append((payload, Counter(words), len(words)))
        self._df.update(set(words))

    def search(self, text, flt: PayloadFilter, limit):
        if not self._docs:
            return []
        n = len(self._docs)
        average = sum(length for _, _, length in self._docs) / n
        query = set(tokens(text))
        scored = []
        for payload, counts, length in self._docs:
            if not flt.allows(payload):
                continue
            score = 0.0
            for word in query & counts.keys():
                idf = math.log(1 + (n - self._df[word] + 0.5) / (self._df[word] + 0.5))
                tf = counts[word]
                score += (
                    idf
                    * tf
                    * (self.k1 + 1)
                    / (tf + self.k1 * (1 - self.b + self.b * length / average))
                )
            if score > 0:
                scored.append((payload, score))
        return sorted(scored, key=lambda item: item[1], reverse=True)[:limit]


class InMemoryEventStore:
    """P01 events and tracks joined to chunk payloads, as the SQL adapter will do."""

    def __init__(
        self,
        chunks: list[IndexPayload],
        events: list[Event],
        tracks: list[Track],
        configurations: list[StoredConfiguration] | None = None,
    ):
        self._chunks = {(c.index_revision_id, c.chunk_id): c for c in chunks if c.chunk_id}
        self._events = events
        self._tracks = {(t.index_revision_id, t.video_id, t.track_id): t for t in tracks}
        self._configurations = list(configurations or [])

    def _areas(self, query: EventQuery, scope: SearchScope):
        geometries = [c.geometry for c in self._configurations if c.camera_id in scope.camera_ids]
        lines = area_ids(geometries, "line", query.line_names) if query.line_names else None
        zones = area_ids(geometries, "zone", query.zone_names) if query.zone_names else None
        return lines, zones

    def _matching(self, query: EventQuery, scope: SearchScope) -> list[tuple[Event, IndexPayload]]:
        found = []
        lines, zones = self._areas(query, scope)
        for event in self._events:
            if (
                event.camera_id not in scope.camera_ids
                or event.index_revision_id not in scope.revision_ids
            ):
                continue
            if scope.t_start_abs and event.t_abs < scope.t_start_abs:
                continue
            if scope.t_end_abs and event.t_abs >= scope.t_end_abs:
                continue
            if not event_filters_match(event, query, lines, zones):
                continue
            track = self._tracks.get((event.index_revision_id, event.video_id, event.track_id))
            if query.subjects and not (
                track and any(subject_matches(s, track) for s in query.subjects)
            ):
                continue
            chunk = self._home_chunk(event)
            if chunk is not None:
                found.append((event, chunk))
        return found

    def _home_chunk(self, event: Event) -> IndexPayload | None:
        chunks = [self._chunks.get((event.index_revision_id, c)) for c in event.chunk_ids]
        chunks = [c for c in chunks if c is not None]
        for chunk in chunks:
            if chunk.t_start <= event.t < chunk.t_end:
                return chunk
        return chunks[0] if chunks else None

    def find(self, query: EventQuery, scope: SearchScope, limit: int) -> list[EventMatch]:
        grouped: dict[str, list[Event]] = defaultdict(list)
        payloads: dict[str, IndexPayload] = {}
        for event, chunk in self._matching(query, scope):
            grouped[chunk.chunk_id].append(event)
            payloads[chunk.chunk_id] = chunk
        matches = [
            EventMatch.for_chunk(
                payloads[chunk_id],
                event_ids=tuple(dict.fromkeys(e.event_id for e in events)),
                confidence=max(e.confidence for e in events),
            )
            for chunk_id, events in grouped.items()
        ]
        return sorted(matches, key=lambda m: m.window.t_start_abs)[:limit]

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        return len({event.event_id for event, _ in self._matching(query, scope)})

    def count_tracks(self, query: EventQuery, scope: SearchScope) -> int:
        return len({(e.camera_id, e.video_id, e.track_id) for e, _ in self._matching(query, scope)})

    def count_by(
        self, query: EventQuery, scope: SearchScope, by: str, timezone: str
    ) -> dict[str, int]:
        groups: dict[str, set] = defaultdict(set)
        for event, _ in self._matching(query, scope):
            groups[group_key(event, by, timezone)].add(event.event_id)
        return {key: len(events) for key, events in sorted(groups.items())}

    def areas(self, scope: SearchScope) -> list[NamedArea]:
        latest: dict[UUID, StoredConfiguration] = {}
        for config in self._configurations:
            if config.camera_id in scope.camera_ids and (
                config.camera_id not in latest or config.version > latest[config.camera_id].version
            ):
                latest[config.camera_id] = config
        return named_areas(latest.values())

    def sequences(
        self, query: SequenceQuery, scope: SearchScope, limit: int
    ) -> list[SequenceMatch]:
        steps = [[event for event, _ in self._matching(step, scope)] for step in query.steps]
        return find_sequences(query, steps, max(limit, 0))


class InMemoryTrackStore:
    """P08 tracks with their P09 events, as the SQL adapter does."""

    def __init__(self, tracks: list[Track], events: list[Event]):
        self._tracks = sorted(tracks, key=track_key)
        self._events = sorted(events, key=lambda e: (e.t_abs, str(e.event_id)))

    def _events_of(self, track: Track, scope: SearchScope) -> tuple[Event, ...]:
        return tuple(
            e
            for e in self._events
            if (e.index_revision_id, e.video_id, e.track_id)
            == (track.index_revision_id, track.video_id, track.track_id)
            and event_in_scope_time(e, scope)
        )

    def _matching(self, query: TrackQuery, scope: SearchScope) -> list[Track]:
        return [
            t for t in self._tracks if track_in_scope(t, scope) and track_filters_match(t, query)
        ]

    def search(self, query: TrackQuery, scope: SearchScope, limit: int) -> list[TrackMatch]:
        matches = []
        for track in self._matching(query, scope)[: max(limit, 0)]:
            events = self._events_of(track, scope)
            matches.append(
                TrackMatch(
                    track,
                    tuple(e.event_id for e in events),
                    tuple(dict.fromkeys(c for e in events for c in e.chunk_ids)),
                )
            )
        return matches

    def count(self, query: TrackQuery, scope: SearchScope) -> int:
        return len(self._matching(query, scope))

    def get(self, ref: TrackRef, scope: SearchScope) -> TrackTimeline | None:
        for track in self._tracks:
            if (track.video_id, track.track_id) == (ref.video_id, ref.track_id) and track_in_scope(
                track, scope
            ):
                return TrackTimeline(track, self._events_of(track, scope))
        return None
