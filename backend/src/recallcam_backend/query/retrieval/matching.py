"""Attribute matching semantics shared by every event-store adapter.

The PostgreSQL adapter must reproduce these rules in SQL so fixture and live
results agree. Unknown colours never match a requested colour: P08 leaves
uncertain colours unset, and a guess would create false evidence.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from recallcam_backend.query.retrieval.models import SearchScope
from recallcam_backend.query.retrieval.ports import (
    NamedArea,
    SequenceMatch,
    SequenceQuery,
    StoredConfiguration,
    TrackQuery,
)
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import SubjectFilter

GROUPINGS = ("camera", "event_type", "hour")


def subject_matches(subject: SubjectFilter, track: Track) -> bool:
    if subject.object_class != track.object_class:
        return False
    attributes = track.attributes
    for name in ("upper_colour", "lower_colour", "colour"):
        wanted = getattr(subject, name)
        if wanted is not None and getattr(attributes, name) != wanted:
            return False
    for wanted in subject.carried:
        if not any(
            item.object_class == wanted.object_class
            and (wanted.colour is None or item.colour == wanted.colour)
            for item in attributes.carried
        ):
            return False
    return True


def area_ids(geometries: Iterable[Mapping], kind: str, names: Iterable[str]) -> set[UUID]:
    """IDs of the lines (`kind="line"`) or zones with one of `names`, case-insensitive,
    over P07 geometries `{"lines": [...], "zones": [...]}`."""
    wanted = {name.strip().casefold() for name in names}
    found = set()
    for geometry in geometries:
        for area in geometry.get(f"{kind}s", []):
            if str(area.get("name", "")).strip().casefold() in wanted:
                found.add(UUID(str(area[f"{kind}_id"])))
    return found


def event_filters_match(
    event: Event, query, lines: set[UUID] | None, zones: set[UUID] | None
) -> bool:
    """Every EventQuery filter except subjects. `lines`/`zones` are the resolved IDs of the
    requested names, or None when the query names none."""
    if query.event_types and event.event_type not in query.event_types:
        return False
    if lines is not None and event.line_id not in lines:
        return False
    if zones is not None and event.zone_id not in zones:
        return False
    if query.tracks and not any(
        ref.video_id == event.video_id and ref.track_id == event.track_id for ref in query.tracks
    ):
        return False
    if query.min_confidence is not None and event.confidence < query.min_confidence:
        return False
    if query.min_duration_seconds is not None:
        if event.t_end is None or event.t_end - event.t < query.min_duration_seconds:
            return False
    return True


def group_key(event: Event, by: str, timezone: str) -> str:
    if by == "camera":
        return str(event.camera_id)
    if by == "event_type":
        return event.event_type.value
    if by == "hour":
        return event.t_abs.astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:00")
    raise ValueError(f"Unknown grouping {by!r}; use one of {', '.join(GROUPINGS)}.")


def named_areas(configurations: Iterable[StoredConfiguration]) -> list[NamedArea]:
    """Every named line and zone of the given configurations, sorted by camera, kind, name."""
    found = [
        NamedArea(config.camera_id, kind, UUID(str(area[f"{kind}_id"])), str(area["name"]))
        for config in configurations
        for kind in ("line", "zone")
        for area in config.geometry.get(f"{kind}s", [])
    ]
    return sorted(found, key=lambda a: (str(a.camera_id), a.kind, a.name.casefold()))


def track_in_scope(track: Track, scope: SearchScope) -> bool:
    """Authorized camera, published revision, and a span overlapping the scope window."""
    return (
        track.camera_id in scope.camera_ids
        and track.index_revision_id in scope.revision_ids
        and (scope.t_end_abs is None or track.t_start_abs < scope.t_end_abs)
        and (scope.t_start_abs is None or track.t_end_abs > scope.t_start_abs)
    )


def track_filters_match(track: Track, query: TrackQuery) -> bool:
    if query.subjects and not any(subject_matches(s, track) for s in query.subjects):
        return False
    if query.min_confidence is not None and track.confidence < query.min_confidence:
        return False
    if (
        query.min_duration_seconds is not None
        and track.t_end - track.t_start < query.min_duration_seconds
    ):
        return False
    return True


def event_in_scope_time(event: Event, scope: SearchScope) -> bool:
    return (scope.t_start_abs is None or event.t_abs >= scope.t_start_abs) and (
        scope.t_end_abs is None or event.t_abs < scope.t_end_abs
    )


def track_key(track: Track) -> tuple:
    return (track.t_start_abs, str(track.video_id), track.track_id)


def event_key(event: Event) -> tuple:
    return (event.t_abs, str(event.event_id))


def find_sequences(
    query: SequenceQuery, step_events: Sequence[Sequence[Event]], limit: int
) -> list[SequenceMatch]:
    """Occurrences of `query` given each step's matching events, earliest first.

    Deterministic and bounded: for each event of the first step, in time order, every next
    step takes its earliest event at or after the previous one (never an event already
    used in this occurrence) on the same track, or camera, within the window. An event of
    the first step starts at most one occurrence.
    """
    window = timedelta(seconds=query.within_seconds)
    ordered = [sorted(events, key=event_key) for events in step_events]

    def group(event: Event) -> tuple:
        if query.same_track:
            return (event.camera_id, event.video_id, event.track_id)
        return (event.camera_id,)

    found: list[SequenceMatch] = []
    for first in ordered[0]:
        if len(found) >= limit:
            break
        chain = [first]
        for candidates in ordered[1:]:
            previous = chain[-1]
            used = {e.event_id for e in chain}
            following = next(
                (
                    e
                    for e in candidates
                    if e.event_id not in used
                    and group(e) == group(first)
                    and event_key(e) >= event_key(previous)
                    and e.t_abs - first.t_abs <= window
                ),
                None,
            )
            if following is None:
                break
            chain.append(following)
        if len(chain) == len(ordered):
            found.append(SequenceMatch(tuple(chain)))
    return found
