"""What P08 and P09 recorded about one followed person or vehicle, for the model and for R11.

P08 leaves a doubtful colour unset and can miss a bag: something not recorded is unknown, not
different. No fact says that something is absent, because a clip cannot show that.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from itertools import combinations
from uuid import UUID

from recallcam_backend.query.retrieval.matching import event_key
from recallcam_backend.query.retrieval.ports import SequenceMatch
from recallcam_backend.query.tools.ports import CaptionedChunk
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import ObjectClass
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import SubjectFilter

SHOWN_SHARE = 1 / 3  # of the chunk or of the track, whichever is shorter
FRAGMENT_SECONDS = 5.0
MAX_CAPTIONS = 2  # per track in a list; `get_track` gives the others
MAX_EVENTS = 6  # the same
COLOURS = ("upper_colour", "lower_colour", "colour")


@dataclass(frozen=True)
class Followed:
    """A listed track, and the others whom its captions may describe."""

    track: Track
    others: tuple[Track, ...] = ()


def may_match(subject: SubjectFilter, track: Track) -> bool:
    """False only when a recorded attribute contradicts the description."""
    seen = track.attributes
    if subject.object_class != track.object_class:
        return False
    for name in COLOURS:
        wanted, known = getattr(subject, name), getattr(seen, name)
        if wanted and known and wanted != known:
            return False
    for bag in subject.carried:
        colours = [i.colour for i in seen.carried if i.object_class == bag.object_class]
        if bag.colour and colours and not {bag.colour, None} & set(colours):
            return False
    return True


def is_fragment(track: Track, has_events: bool) -> bool:
    """A short second detection of someone already followed: P08 measured nothing on it."""
    seen = track.attributes
    measured = seen.upper_colour or seen.lower_colour or seen.colour or seen.carried or has_events
    return not measured and track.t_end - track.t_start < FRAGMENT_SECONDS


def chunks_showing(span: TimeRange, chunks: Sequence[CaptionedChunk]) -> list[CaptionedChunk]:
    """Chunks that hold a fair part of the span. The others mostly describe someone else."""
    length = span.t_end - span.t_start
    return [
        c
        for c in chunks
        if _shared(c.span, span) >= SHOWN_SHARE * min(length, c.span.t_end - c.span.t_start)
    ]


def main_captions(span: TimeRange, chunks: Sequence[CaptionedChunk]) -> str | None:
    """Captions of the chunks that show most of the span, in time order."""
    described = [c for c in chunks if c.text]
    best = sorted(described, key=lambda c: -_shared(c.span, span))[:MAX_CAPTIONS]
    return " ".join(c.text for c in described if c in best) or None


def cannot_be_one_person(one: Track, other: Track) -> bool:
    """Both in view at once on one camera, or two different recorded colours."""
    if one.video_id == other.video_id and _shared(one, other) > 0:
        return True
    a, b = one.attributes, other.attributes
    colours = ((getattr(a, name), getattr(b, name)) for name in COLOURS)
    return any(first and second and first != second for first, second in colours)


def as_one_person(chosen: Sequence[str], listed: Mapping[str, Followed]) -> list[str]:
    """`chosen` if these tracks can be one person, else the best list to use instead.

    A caption describes a whole scene, so the track of someone who only stood next to the
    person looks right too. For someone filmed alone the caption is certain: start from those.
    Leave out who cannot be the same person, and take whoever was filmed with them and can.
    """

    def fits(one: str, group: Sequence[str]) -> bool:
        track = listed[one].track
        return not any(cannot_be_one_person(track, listed[other].track) for other in group)

    certain = [one for one in chosen if not listed[one].others]
    if not all(fits(a, [b]) for a, b in combinations(certain, 2)):
        return list(chosen)  # certain captions show the detail on several people

    def group_of(start: str) -> list[str]:
        group = [start]
        for one in [*certain, *chosen]:
            if one not in group and fits(one, group):
                group.append(one)
        for left in [one for one in chosen if one not in group]:
            beside = {t.track_id for t in listed[left].others}
            video = listed[left].track.video_id
            for one, followed in listed.items():
                near = followed.track.video_id == video and followed.track.track_id in beside
                if near and one not in group and fits(one, group):
                    group.append(one)
        return group

    best = max((group_of(one) for one in certain[:1] or chosen), key=len)
    return sorted(best, key=lambda one: listed[one].track.t_start_abs)


def separate(found: Sequence[SequenceMatch]) -> list[SequenceMatch]:
    """The occurrences that start after the previous one of the same track ended.

    Someone who hesitates at the edge of a zone enters it twice, then leaves once: R03 pairs
    both entries with the same exit, and that is still one visit.
    """
    kept: list[SequenceMatch] = []
    ended: dict[tuple, tuple] = {}
    for match in found:  # earliest first
        first, last = match.events[0], match.events[-1]
        track = (first.video_id, first.track_id)
        if track not in ended or event_key(first) > ended[track]:
            ended[track] = event_key(last)
            kept.append(match)
    return kept


def facts(
    followed: Followed,
    events: Sequence[Event],
    areas: Mapping[UUID, str],
    zone: tzinfo,
    limit: int = MAX_EVENTS,
) -> tuple[str, ...]:
    """Appearance, dated events, then the others in the same footage: "person, upper black,
    lower unknown", "22:00:36 ENTRY Hall crossing", "also in view: person, ..."."""
    found = [look(followed.track), *dated(events[:limit], areas, zone)]
    if len(events) > limit:
        found.append("more events follow")
    found += sorted({f"also in view: {look(other)}" for other in followed.others})
    return tuple(found)


def dated(events: Sequence[Event], areas: Mapping[UUID, str], zone: tzinfo) -> tuple[str, ...]:
    return tuple(_event(event, areas, zone) for event in events)


def look(track: Track) -> str:
    seen = track.attributes
    if track.object_class == ObjectClass.PERSON:
        colours = [("upper", seen.upper_colour), ("lower", seen.lower_colour)]
    else:
        colours = [("colour", seen.colour)]
    words = [track.object_class.value]
    words += [f"{part} {value.value}" if value else f"{part} unknown" for part, value in colours]
    words += [
        (
            f"carrying {item.colour.value} {item.object_class.value}"
            if item.colour
            else f"carrying {item.object_class.value}"
        )
        for item in seen.carried
    ]
    return ", ".join(words)


def _event(event: Event, areas: Mapping[UUID, str], zone: tzinfo) -> str:
    def clock(moment: datetime) -> str:
        return moment.astimezone(zone).strftime("%H:%M:%S")

    when = clock(event.t_abs)
    if event.t_end_abs is not None:
        when += f"-{clock(event.t_end_abs)}"
    parts = [when, event.event_type.value]
    if name := areas.get(event.line_id or event.zone_id):
        parts.append(name)
    if event.t_end is not None:
        parts.append(f"({round(event.t_end - event.t)} s)")
    return " ".join(parts)


def _shared(one: TimeRange, other: TimeRange) -> float:
    return min(one.t_end, other.t_end) - max(one.t_start, other.t_start)
