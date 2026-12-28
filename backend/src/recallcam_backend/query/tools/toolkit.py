"""R09 typed tools for one question, bound to the caller, the plan and the live catalogue.

Rules shared by every tool:
- The model can only narrow the question. Planned cameras, time range, subjects and event
  types always apply, whatever the model writes.
- Access is rebuilt from a fresh catalogue on each call, and results are re-checked after it.
- Free text written by the model passes the sensitive-attribute filter again.
- "Could not look" raises ToolError. Only a real search may return nothing.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from math import ceil
from typing import Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from recallcam_backend.query.authorization import (
    AccessDenied,
    Caller,
    Catalogue,
    build_scope,
    filter_visible,
)
from recallcam_backend.query.planner import find_sensitive
from recallcam_backend.query.ranking import Ranker, RankingUnavailable, grounding_window
from recallcam_backend.query.retrieval import (
    EventQuery,
    EventRetriever,
    HybridSearch,
    RetrievalHit,
    SearchScope,
    SequenceQuery,
    TrackQuery,
    TrackRef,
    query_text,
)
from recallcam_backend.query.retrieval.matching import event_key, subject_matches
from recallcam_backend.query.retrieval.ports import (
    MAX_SEQUENCE_SECONDS,
    MAX_SEQUENCE_STEPS,
    NamedArea,
    SequenceMatch,
    TrackMatch,
    TrackStore,
    TrackTimeline,
)
from recallcam_backend.query.tools.base import (
    Overview,
    Scene,
    Tool,
    ToolError,
    ToolResult,
    evidence_from_ranked,
    evidence_key,
)
from recallcam_backend.query.tools.ports import (
    CaptionedChunk,
    CaptionStore,
    ClipInspector,
    Grounder,
    SummaryStore,
)
from recallcam_backend.query.tools.tracks import (
    Followed,
    as_one_person,
    chunks_showing,
    dated,
    facts,
    is_fragment,
    look,
    main_captions,
    may_match,
    separate,
)
from recallcam_shared.contracts.answer import Citation, EvidenceItem
from recallcam_shared.contracts.common import NonEmptyStr, TimeRange
from recallcam_shared.contracts.enums import EventType, SummaryLevel
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.query import (
    Aggregation,
    QueryErrorCode,
    QueryPlan,
    QueryTimeRange,
    QuestionType,
    RankedCandidate,
    RankedResults,
    Retriever,
    SubjectFilter,
)

PRODUCER_VERSION = "r09-tools/0.3"
TEXT_RETRIEVERS = (Retriever.DENSE_CAPTION, Retriever.DENSE_VISUAL, Retriever.BM25)
NOT_CONFIGURED = "not configured"
MAX_SUMMARIES = 24
SUMMARY_LEVELS = (SummaryLevel.TEN_MINUTES, SummaryLevel.HOUR, SummaryLevel.DAY)
MIN_GAP = timedelta(minutes=1)
MAX_INSPECTION_SECONDS = 150.0
MAX_TRACKS = 16  # listed at once, in time order
MAX_TRACK_CLIPS = 12  # of one followed track, spread over its span
MAX_TRACK_EVENTS = 40
MAX_REREAD = 4  # captions repeated when the model forgot to judge a track
# Camera time whose tracks may be read: the R03 store loads all of them before filtering.
TRACK_TIME = timedelta(hours=24)
SCENE_TRACK_TIME = timedelta(hours=2)  # the same, for the list given with the question
MAX_TRACKS_READ = 2_000
MAX_AREAS = 30  # names given to the model
SEQUENCE_SECONDS = 600.0  # between events of different people, unless the question says
# What P09 records with an area or a duration. Another pair would count a false zero.
LINE_EVENTS = {EventType.ENTRY, EventType.EXIT}
ZONE_EVENTS = {EventType.ZONE_ENTER, EventType.ZONE_EXIT, EventType.DWELL}
TIMED_EVENTS = {EventType.STOP, EventType.DWELL, EventType.LOITERING}


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Narrowing(_Arguments):
    """Optional limits inside the question's own cameras and period."""

    camera_ids: list[UUID] = Field(
        default_factory=list, description="Search only these cameras. Empty: all allowed cameras."
    )
    t_start_abs: AwareDatetime | None = Field(
        default=None, description="Start, ISO 8601 with offset. Give both times or neither."
    )
    t_end_abs: AwareDatetime | None = Field(default=None, description="End, exclusive.")

    @model_validator(mode="after")
    def complete_range(self) -> Self:
        if (self.t_start_abs is None) != (self.t_end_abs is None):
            raise ValueError("Give both t_start_abs and t_end_abs, or neither.")
        if self.t_start_abs and self.t_end_abs <= self.t_start_abs:
            raise ValueError("t_end_abs must follow t_start_abs.")
        return self


class SearchChunksArguments(Narrowing):
    text: NonEmptyStr = Field(
        max_length=300, description="Short English description of what should be visible."
    )


LINE = Field(default=None, description="Name of a line of areas, for ENTRY and EXIT only.")
ZONE = Field(
    default=None,
    description="Name of a zone of areas, for ZONE_ENTER, ZONE_EXIT and DWELL only.",
)
DURATION = Field(
    default=None, ge=0, description="Shortest duration, for STOP, DWELL and LOITERING only."
)


def _blank_is_none(value: Any) -> Any:
    return value.strip() or None if isinstance(value, str) else value


class QueryEventsArguments(Narrowing):
    event_types: list[EventType] = Field(
        default_factory=list,
        description=(
            "The one event type that means the same as the question. ENTRY, EXIT: someone "
            "crosses the camera's line, in or out. ZONE_ENTER, ZONE_EXIT: a zone drawn on the "
            "image. STOP, DWELL, LOITERING: someone stays. Empty: the question's own types."
        ),
    )
    subjects: list[SubjectFilter] = Field(
        default_factory=list, description="Only when the question itself names no subject."
    )
    line: str | None = LINE
    zone: str | None = ZONE
    min_duration_seconds: float | None = DURATION
    count: Literal["events", "tracks"] = Field(
        default="events",
        description=(
            "events: how many times it happened. tracks: how many people or vehicles did it, "
            "each one counted once while it is followed."
        ),
    )

    _blank = field_validator("line", "zone", mode="before")(_blank_is_none)


class SequenceStep(_Arguments):
    event_type: EventType
    line: str | None = LINE
    zone: str | None = ZONE
    min_duration_seconds: float | None = DURATION
    subjects: list[SubjectFilter] = Field(
        default_factory=list, description="Who or what does this step, if the question says it."
    )

    _blank = field_validator("line", "zone", mode="before")(_blank_is_none)


class FindSequenceArguments(Narrowing):
    steps: list[SequenceStep] = Field(
        min_length=2,
        max_length=MAX_SEQUENCE_STEPS,
        description="The events in the order asked about, such as ENTRY, then ZONE_ENTER.",
    )
    within_seconds: float | None = Field(
        default=None,
        gt=0,
        le=MAX_SEQUENCE_SECONDS,
        description="Longest time from the first event to the last, if the question gives one.",
    )
    same_track: bool = Field(
        default=True,
        description=(
            "true: one person or vehicle does all of it, without leaving the view. false: "
            "different people, or someone who left the view and came back."
        ),
    )


class SearchTracksArguments(Narrowing):
    subjects: list[SubjectFilter] = Field(
        default_factory=list,
        description="Class, clothing colours, carried bags. Empty: the question's own subjects.",
    )
    min_duration_seconds: float | None = Field(
        default=None, ge=0, description="Only those seen at least this long without interruption."
    )


class CountChosenTracksArguments(Narrowing):
    event_type: EventType = Field(
        description="The one that means the same as the question, such as ENTRY for coming in."
    )
    tracks: list[str] = Field(
        min_length=1, description="Ids of every track that shows the person asked about: c12, c15."
    )
    other_tracks: list[str] = Field(
        default_factory=list,
        description="Ids of all the other tracks with this event: they show someone else.",
    )
    several_people: bool = Field(
        default=False,
        description="true only if the question is about different people, not one person.",
    )
    line: str | None = LINE
    zone: str | None = ZONE

    _blank = field_validator("line", "zone", mode="before")(_blank_is_none)


class GetTrackArguments(_Arguments):
    evidence_id: str = Field(description="Id of a track already listed, such as c12.")


class GetSummaryArguments(Narrowing):
    level: SummaryLevel = Field(
        default=SummaryLevel.HOUR, description="Start coarse, then use TEN_MINUTES for details."
    )


class GroundMomentArguments(_Arguments):
    evidence_id: str = Field(description="Id of a clip already found, such as c1.")
    text: NonEmptyStr | None = Field(
        default=None, max_length=300, description="What to locate. Default: the question's search."
    )


class InspectClipArguments(_Arguments):
    evidence_id: str = Field(description="Id of a clip already found, such as c1.")
    question: NonEmptyStr = Field(max_length=300, description="What to check in the clip.")


@dataclass(frozen=True)
class _BoundTool:
    name: str
    description: str
    arguments: type[BaseModel]
    handler: Callable[[Any, Mapping[str, Citation], float], ToolResult]
    had_index: Callable[[], bool]

    def run(
        self, arguments: Any, *, evidence: Mapping[str, Citation], timeout: float
    ) -> ToolResult:
        try:
            return self.handler(arguments, evidence, timeout)
        except AccessDenied as error:
            if (
                error.code == QueryErrorCode.INDEX_UNAVAILABLE
                and not evidence
                and not self.had_index()
            ):
                return ToolResult(
                    {
                        "availability": "no_index",
                        "message": "No published indexed recordings cover the requested cameras. "
                        "No footage search or event count was possible. This is not a zero count "
                        "and does not mean that nothing happened.",
                    }
                )
            raise ToolError(str(error)) from error


@dataclass
class _FilteredEvents(EventRetriever):
    """R03 events with the filters that a plan cannot hold."""

    filters: Mapping[str, Any] = field(default_factory=dict)
    by_track: bool = False

    def search(self, query: EventQuery, scope: SearchScope, limit: int) -> list[RetrievalHit]:
        return super().search(replace(query, **self.filters), scope, limit)

    def count(self, query: EventQuery, scope: SearchScope) -> int:
        query = replace(query, **self.filters)
        return (self.store.count_tracks if self.by_track else self.store.count)(query, scope)


@dataclass
class Toolkit:
    """One scoped toolkit per question; every schema is available, even with no archive."""

    query_id: UUID
    plan: QueryPlan
    caller: Caller
    catalogue: Callable[[], Catalogue]  # reads current database state at each call
    ranker: Ranker
    default_timezone: str
    captions: CaptionStore | None = None
    tracks: TrackStore | None = None
    summaries: SummaryStore | None = None
    grounder: Grounder | None = None
    inspector: ClipInspector | None = None
    recording_seconds: Mapping[UUID, float] = field(default_factory=dict)
    _candidates: dict[tuple, RankedCandidate] = field(default_factory=dict, init=False)
    _followed: dict[tuple, list[Followed]] = field(default_factory=dict, init=False)  # by clip
    _had_index: bool = field(default=False, init=False)

    def tools(self) -> list[Tool]:
        search = self.ranker.search
        offered = [
            (
                search.caption or search.visual or search.lexical,
                "search_chunks",
                "Find clips matching a visual description. Use it for appearance and actions.",
                SearchChunksArguments,
                self._search_chunks,
            ),
            (
                search.events,
                "query_events",
                "Count and list recorded events (entries, exits, zones, stops, dwell). "
                "The only source for counts.",
                QueryEventsArguments,
                self._query_events,
            ),
            (
                search.events,
                "find_sequence",
                "Find and count events that follow each other in a given order, such as coming "
                "in, then staying in a zone.",
                FindSequenceArguments,
                self._find_sequence,
            ),
            (
                self.tracks,
                "search_tracks",
                "List the people or vehicles that the cameras followed, by visible appearance, "
                "with exact times and events. For a period or a description not listed yet.",
                SearchTracksArguments,
                self._search_tracks,
            ),
            (
                self.tracks,
                "count_chosen_tracks",
                "Count the events of the tracks you choose. For someone known only by a detail "
                "of the captions that query_events cannot filter, such as a print or a hat.",
                CountChosenTracksArguments,
                self._count_chosen_tracks,
            ),
            (
                self.tracks,
                "get_track",
                "Follow one listed track: all its events and clips, in time order.",
                GetTrackArguments,
                self._get_track,
            ),
            (
                self.summaries,
                "get_summary",
                "Read summaries of a period, in time order. Use it first for long periods.",
                GetSummaryArguments,
                self._get_summary,
            ),
            (
                self.grounder,
                "ground_moment",
                "Find the exact start and end of something inside a clip already found.",
                GroundMomentArguments,
                self._ground_moment,
            ),
            (
                self.inspector,
                "inspect_clip",
                "Look at a clip already found to check a visible detail. Slow: use it last.",
                InspectClipArguments,
                self._inspect_clip,
            ),
        ]
        return [_BoundTool(*spec, lambda: self._had_index) for _, *spec in offered]

    def seed(self, results: RankedResults) -> dict[UUID, str]:
        """Register first-pass R05 results so they can be refined, and return their captions."""
        self._remember(results)
        self._had_index = True
        return self._captions(results)

    def overview(self) -> Overview | None:
        """First look at a long period, before any model call (coarse-to-fine).

        Uses ten-minute summaries up to two hours, hours up to a day, then days. Finer levels
        fill what the first level leaves uncovered. Whatever remains is reported as a gap.
        """
        period = self.plan.time_range
        if self.plan.question_type != QuestionType.RANGE_SUMMARY or self.summaries is None:
            return None
        length = period.t_end_abs - period.t_start_abs
        first = 0 if length <= timedelta(hours=2) else 1 if length <= timedelta(days=1) else 2
        while True:
            chosen = self._summary_items(SUMMARY_LEVELS[first], self.plan)
            if len(chosen) <= MAX_SUMMARIES or first == len(SUMMARY_LEVELS) - 1:
                break
            first += 1
        chosen = chosen[:MAX_SUMMARIES]
        for level in reversed(SUMMARY_LEVELS[:first]):
            for item in self._summary_items(level, self.plan):
                if len(chosen) < MAX_SUMMARIES and not any(_overlap(item, c) for c in chosen):
                    chosen.append(item)
        chosen.sort(key=lambda i: (i.t_start_abs, str(i.clip.camera_id)))
        return Overview(tuple(chosen), _gaps(chosen, period))

    def scene(self) -> Scene:
        """Lines and zones to name and, for a short period, everyone followed in it."""
        scope = self._scope(self.plan)
        tracks = None
        if self.tracks is not None and _camera_time(self.plan, scope) <= SCENE_TRACK_TIME:
            try:
                found, everyone = self._find_tracks(self.plan)
                if len(found) <= MAX_TRACKS:
                    tracks = self._listed(found, everyone, self.plan)
            except ToolError:  # a crowd: the model has to choose where to look
                pass
        return Scene(tuple(self._areas(scope)[:MAX_AREAS]), tracks)

    # --- tools -------------------------------------------------------------

    def _search_chunks(self, arguments: SearchChunksArguments, *_: object) -> ToolResult:
        _check_text(arguments.text)
        plan = _variant(
            self._narrow(arguments),
            question_type=QuestionType.EVENT_SEARCH,
            aggregation=Aggregation.NONE,
            search_text=arguments.text,
        )
        results, skipped = self._rank(plan)
        if all(retriever in skipped for retriever in TEXT_RETRIEVERS):
            raise ToolError("Text search is unavailable.")
        content: dict = {"low_confidence": results.low_confidence}
        missing = sorted(r.value for r, reason in skipped.items() if reason == NOT_CONFIGURED)
        if missing:
            content["unavailable_retrievers"] = missing
        return ToolResult(content, self._evidence(results))

    def _query_events(self, arguments: QueryEventsArguments, *_: object) -> ToolResult:
        plan = self._narrow(arguments)
        event_types = arguments.event_types or plan.event_types
        if plan.event_types and not set(event_types) <= set(plan.event_types):
            raise ToolError(f"The question is limited to {[e.value for e in plan.event_types]}.")
        if plan.subjects and arguments.subjects and arguments.subjects != plan.subjects:
            raise ToolError("The question's own subjects already apply. Leave subjects empty.")
        subjects = plan.subjects or arguments.subjects
        if not event_types:
            raise ToolError(
                "Give event_types. One passage can record an entry, an exit and zone events: "
                "their total is not a number of people or passages."
            )
        counting = _variant(
            plan,
            question_type=QuestionType.COUNTING,
            aggregation=Aggregation.COUNT,
            event_types=event_types,
            subjects=subjects,
        )
        before = self._scope(counting)
        filters = self._event_filters(arguments, set(event_types), before)
        by_track = arguments.count == "tracks"
        results, _ = self._rank(counting, filters, by_track)
        self._check_same_archive(counting, before)
        content = {
            "event_types": [e.value for e in event_types],
            "subjects": [s.model_dump(mode="json", exclude_none=True) for s in subjects],
            "counted": arguments.count,
            "clips_shown": len(results.candidates),
        }
        content |= {k: v for k in ("line", "zone") if (v := getattr(arguments, k))}
        if counting.time_range:
            content["t_start_abs"] = counting.time_range.t_start_abs.isoformat()
            content["t_end_abs"] = counting.time_range.t_end_abs.isoformat()
        return ToolResult(
            content,
            self._evidence(results),
            count=results.count,
            refined=bool(filters) or by_track,
        )

    def _find_sequence(self, arguments: FindSequenceArguments, *_: object) -> ToolResult:
        """Recorded events in the asked order. SQL and code pair them, never the model.

        A step may have a type that the plan does not name: "came in, then went to the sofa"
        still asks about entries, only fewer of them.
        """
        plan, steps = self._narrow(arguments), arguments.steps
        if plan.event_types and not {s.event_type for s in steps} & set(plan.event_types):
            raise ToolError(f"The question is limited to {[e.value for e in plan.event_types]}.")
        asked = {subject.object_class for subject in plan.subjects}
        for step in steps:
            if asked and step.subjects and asked.isdisjoint(s.object_class for s in step.subjects):
                raise ToolError("The question's own subjects already apply. Leave subjects empty.")
        self._check_tracks_readable(plan)
        if self.ranker.search.events is None:
            raise ToolError("Event search is unavailable.")
        scope = self._scope(plan)
        matching, everyone = self._find_tracks(plan)
        owners = {match.ref: match for match in matching if match.event_ids}
        window = arguments.within_seconds
        if window is None and not arguments.same_track:
            window = SEQUENCE_SECONDS
        found = self._in_order(arguments, window, owners, scope)
        self._check_same_archive(plan, scope)

        wanted = [self._wanted(step.subjects) for step in steps]
        certain = sum(
            all(
                _all_match(groups, owners[_ref(event)], subject_matches)
                for groups, event in zip(wanted, match.events, strict=True)
            )
            for match in found
        )
        events: dict[TrackRef, dict[UUID, Event]] = {}
        for event in (event for match in found for event in match.events):
            events.setdefault(_ref(event), {})[event.event_id] = event
        zone, areas = self._zone(), self._area_names(scope)
        content: dict = {
            "steps": [step.model_dump(mode="json", exclude_defaults=True) for step in steps],
            "found": [", then ".join(dated(m.events, areas, zone)) for m in found[:MAX_TRACKS]],
        }
        if window is not None:
            content["within_seconds"] = window
        if note := _sequence_note(arguments.same_track, len(found), certain):
            content["note"] = note
        result = self._listed(
            [owners[ref] for ref in list(events)[:MAX_TRACKS]],
            everyone,
            plan,
            content,
            {ref: sorted(own.values(), key=event_key) for ref, own in events.items()},
        )
        # As in query_events, a colour that could not be read is not counted. Nor is it a zero.
        count = certain if certain or not found else None
        return replace(result, count=count, refined=True)

    def _in_order(
        self,
        arguments: FindSequenceArguments,
        window: float | None,
        owners: Mapping[TrackRef, TrackMatch],
        scope: SearchScope,
    ) -> list[SequenceMatch]:
        """Occurrences by the tracks that may be the asked ones, earliest first.

        Who does each step is settled before R03 pairs the events: it takes the first one that
        follows, which may be by someone else.
        """
        queries = tuple(
            EventQuery(
                (step.event_type,),
                tracks=tuple(
                    ref
                    for ref, match in owners.items()
                    if _all_match(self._wanted(step.subjects), match, may_match)
                ),
                **self._event_filters(step, {step.event_type}, scope),
            )
            for step in arguments.steps
        )
        if not all(query.tracks for query in queries):  # for R03, no track means no filter
            return []
        query = SequenceQuery(queries, window or MAX_SEQUENCE_SECONDS, arguments.same_track)
        found = self.ranker.search.events.store.sequences(query, scope, MAX_TRACKS_READ)
        if len(found) == MAX_TRACKS_READ:
            raise ToolError("Too many events. Give a shorter period or fewer cameras.")
        return separate(found) if arguments.same_track else found

    def _search_tracks(self, arguments: SearchTracksArguments, *_: object) -> ToolResult:
        plan = self._narrow(arguments)
        self._check_tracks_readable(plan)
        found, everyone = self._find_tracks(
            plan, arguments.subjects, arguments.min_duration_seconds or 0
        )
        content: dict = {}
        if len(found) > MAX_TRACKS:
            # Those with a colour that could not be read come after the certain matches.
            wanted = self._wanted(arguments.subjects)
            certain = [m for m in found if _all_match(wanted, m, subject_matches)]
            if wanted and certain and len(certain) < len(found):
                content["not_listed"] = "tracks with an unknown colour: use a shorter period"
                found = certain
        if len(found) > MAX_TRACKS:
            following = found[MAX_TRACKS].track.t_start_abs.astimezone(self._zone())
            content["more_from"] = following.isoformat(timespec="seconds")
        return self._listed(found[:MAX_TRACKS], everyone, plan, content)

    def _count_chosen_tracks(
        self, arguments: CountChosenTracksArguments, evidence: Mapping[str, Citation], *_: object
    ) -> ToolResult:
        """SQL count over tracks that the model recognised by their captions.

        It is given only once the model has judged every track with this event: a short
        selection would be a wrong count. Colours are not filtered in SQL, because one that
        P08 could not read would drop the person.
        """
        plan, kind = self._narrow(arguments), arguments.event_type
        if plan.event_types and kind not in plan.event_types:
            raise ToolError(f"The question is limited to {[e.value for e in plan.event_types]}.")
        self._check_tracks_readable(plan)
        events, scope = self.ranker.search.events, self._scope(plan)
        if events is None:
            raise ToolError("Event counts are unavailable.")
        chosen = self._chosen(arguments.tracks, evidence)
        others = self._chosen(arguments.other_tracks, evidence)
        if both := sorted(chosen.keys() & others.keys()):
            raise ToolError(f"{', '.join(both)}: in tracks or in other_tracks, not in both.")
        query = EventQuery((kind,), **self._event_filters(arguments, {kind}, scope))
        listed = {
            clip.id: known[0]
            for clip in evidence.values()
            if len(known := self._followed.get(evidence_key(clip), [])) == 1
        }
        having = self._tracks_with(query, plan, scope)
        self._check_all_judged(having, {**chosen, **others}, listed, evidence, kind)
        if not arguments.several_people:
            _check_one_person(chosen, listed)
        refs = {evidence_id: _ref(known.track) for evidence_id, known in chosen.items()}
        count = events.store.count(replace(query, tracks=tuple(refs.values())), scope)
        self._check_same_archive(plan, scope)
        items = [
            EvidenceItem.model_validate(evidence[evidence_id].model_dump(exclude={"id"}))
            for evidence_id, ref in refs.items()
            if ref in having
        ]
        items.sort(key=lambda i: i.t_start_abs)
        content: dict = {"event_types": [kind.value], "tracks": list(chosen)}
        content |= {k: v for k in ("line", "zone") if (v := getattr(arguments, k))}
        return ToolResult(content, tuple(self._visible(items, plan)), count=count, refined=True)

    def _get_track(
        self, arguments: GetTrackArguments, evidence: Mapping[str, Citation], *_: object
    ) -> ToolResult:
        scope = self._scope(self.plan)
        if self.tracks is None:
            raise ToolError("Track search is not configured.")
        (known,) = self._chosen([arguments.evidence_id], evidence).values()
        timeline = self.tracks.get(_ref(known.track), scope)
        found = None if timeline is None else self._clip(timeline, known.others, self.plan)
        if found is None:
            raise ToolError("This track is no longer available.")
        first, followed, chunks = found
        track, events = timeline.track, timeline.events
        zone, areas = self._zone(), self._area_names(scope)
        items = [first]
        records = [facts(followed, events, areas, zone, limit=MAX_TRACK_EVENTS)]
        described = [c for c in chunks if c.text]
        for chunk in described[:: ceil(len(described) / MAX_TRACK_CLIPS) or 1]:
            span = _within(chunk.span, self.plan.time_range)
            inside = [e for e in events if span.t_start_abs <= e.t_abs < span.t_end_abs]
            items.append(self._item(track, span, [chunk.chunk_id], chunk.text))
            records.append(dated(inside, areas, zone))
        return self._recorded(items, records, self.plan, {})

    def _get_summary(self, arguments: GetSummaryArguments, *_: object) -> ToolResult:
        if self.summaries is None:
            self._scope(self.plan)
            raise ToolError("The summary reader is not configured.")
        items = self._summary_items(arguments.level, self._narrow(arguments))
        if not items:
            # Missing summaries say nothing about the footage.
            raise ToolError(
                f"No {arguments.level.value} summary lies inside this period. "
                "Try a finer level or search_chunks."
            )
        if len(items) > MAX_SUMMARIES:
            raise ToolError("Too many summaries. Use a shorter period or a coarser level.")
        return ToolResult({"level": arguments.level.value}, tuple(items))

    def _ground_moment(
        self, arguments: GroundMomentArguments, evidence: Mapping[str, Citation], timeout: float
    ) -> ToolResult:
        self._scope(self.plan)
        clip = self._known(arguments.evidence_id, evidence)
        if self.grounder is None:
            raise ToolError("The temporal grounding service is not configured.")
        candidate = self._candidates.get(evidence_key(clip))
        if candidate is None:
            raise ToolError("Only clips from search_chunks or query_events can be refined.")
        text = arguments.text or query_text(self.plan)
        if text is None:
            raise ToolError("Give the text to locate.")
        _check_text(text)
        # The HTTP/frame adapter cooperates with the remaining agent budget. Existing
        # in-memory grounder ports retain their three-argument interface.
        bounded = getattr(self.grounder, "ground_with_timeout", None)
        if callable(bounded):
            moments = bounded(text, candidate, self._window(candidate), timeout=timeout)
        else:
            moments = self.grounder.ground(text, candidate, self._window(candidate))
        items = []
        for moment in moments:
            if moment.candidate_id != candidate.candidate_id:
                raise ToolError("Grounding returned a moment from another clip.")
            items.append(
                EvidenceItem(
                    **_span(moment),
                    video_id=moment.video_id,
                    index_revision_id=moment.index_revision_id,
                    clip=moment.clip,
                    score=moment.score,
                    found_by=clip.found_by,
                    caption=clip.caption,
                    candidate_id=moment.candidate_id,
                )
            )
        visible = self._visible(items, self.plan)
        return ToolResult({"refined_from": clip.id, "moments": len(visible)}, tuple(visible))

    def _inspect_clip(
        self, arguments: InspectClipArguments, evidence: Mapping[str, Citation], timeout: float
    ) -> ToolResult:
        self._scope(self.plan)
        clip = self._known(arguments.evidence_id, evidence)
        if self.inspector is None:
            raise ToolError("The clip inspection service is not configured.")
        if clip.t_end - clip.t_start > MAX_INSPECTION_SECONDS:
            raise ToolError("This clip is too long to inspect. Search for a shorter one.")
        _check_text(arguments.question)
        seen = self.inspector.inspect(
            clip, user_question=self.plan.question, focus=arguments.question, timeout=timeout
        )
        if find_sensitive(seen.text):
            raise ToolError("The observation was withheld by the sensitive-attribute filter.")
        data = clip.model_dump(exclude={"id"}) | {"verified": seen.supports_question}
        item = EvidenceItem.model_validate(data)
        visible = tuple(self._visible([item], self.plan))
        if not visible:
            raise ToolError("This clip is no longer available.")
        return ToolResult(
            {
                "observation": seen.text,
                "focus": arguments.question,
                "supports_user_question": seen.supports_question,
            },
            visible,
        )

    # --- tracks and areas ---------------------------------------------------

    def _find_tracks(
        self,
        plan: QueryPlan,
        subjects: Sequence[SubjectFilter] = (),
        min_seconds: float = 0,
    ) -> tuple[list[TrackMatch], list[Track]]:
        """Tracks that may be the asked ones, in time order, and everyone followed then.

        A colour or a bag that P08 did not record is not a mismatch: the R03 filters alone
        would hide those people. The store therefore only filters on the class.
        """
        wanted = self._wanted(subjects)
        classes = {s.object_class for s in wanted[-1]} if wanted else set()
        query = TrackQuery(
            tuple(SubjectFilter.model_validate({"class": c}) for c in sorted(classes))
        )
        found = self.tracks.search(query, self._scope(plan), MAX_TRACKS_READ)
        if len(found) == MAX_TRACKS_READ:
            raise ToolError("Too many tracks. Give a shorter period or fewer cameras.")
        found = [m for m in found if not is_fragment(m.track, bool(m.event_ids))]
        matching = [
            m
            for m in found
            if _all_match(wanted, m, may_match) and m.track.t_end - m.track.t_start >= min_seconds
        ]
        return matching, [m.track for m in found]

    def _check_tracks_readable(self, plan: QueryPlan) -> None:
        if self.tracks is None:
            raise ToolError("Track search is not configured.")
        if _camera_time(plan, self._scope(plan)) > TRACK_TIME:
            raise ToolError(
                "Give a shorter period or fewer cameras: tracks are read for at most "
                f"{TRACK_TIME // timedelta(hours=1)} hours of one camera."
            )

    def _tracks_with(
        self, query: EventQuery, plan: QueryPlan, scope: SearchScope
    ) -> dict[TrackRef, Track]:
        """The tracks that may be the asked ones and have such an event."""
        found, _ = self._find_tracks(plan)
        owner = {event_id: match for match in found for event_id in match.event_ids}
        clips = self.ranker.search.events.store.find(query, scope, MAX_TRACKS_READ)
        matches = [owner[e] for clip in clips for e in clip.event_ids if e in owner]
        return {match.ref: match.track for match in matches}

    def _check_all_judged(
        self,
        having: Mapping[TrackRef, Track],
        judged: Mapping[str, Followed],
        listed: Mapping[str, Followed],
        evidence: Mapping[str, Citation],
        kind: EventType,
    ) -> None:
        missing = having.keys() - {_ref(known.track) for known in judged.values()}
        if not missing:
            return
        ids = {_ref(known.track): evidence_id for evidence_id, known in listed.items()}
        to_judge = sorted(
            (ids[ref] for ref in missing if ref in ids), key=lambda i: listed[i].track.t_start_abs
        )
        unseen = sorted(having[ref].t_start_abs for ref in missing if ref not in ids)
        steps = []
        if to_judge:
            steps.append(f"Add each of these to tracks or to other_tracks: {', '.join(to_judge)}.")
            # Read again just before deciding, a small model judges much better.
            steps += [
                f"{i} ({look(listed[i].track)}): {evidence[i].caption}"
                for i in to_judge[:MAX_REREAD]
                if evidence[i].caption
            ]
        if unseen:
            first, last = (
                moment.astimezone(self._zone()).isoformat(timespec="seconds")
                for moment in (unseen[0], unseen[-1])
            )
            steps.append(
                f"{len(unseen)} tracks with {kind.value} are not listed yet: call search_tracks "
                f"for the period from {first} to just after {last}."
            )
        raise ToolError(f"The count needs every track with {kind.value}. {' '.join(steps)}")

    def _wanted(self, subjects: Sequence[SubjectFilter]) -> list[Sequence[SubjectFilter]]:
        """The question's own subjects always apply; the model may only add to them."""
        return [group for group in (self.plan.subjects, subjects) if group]

    def _listed(
        self,
        found: Sequence[TrackMatch],
        everyone: Sequence[Track],
        plan: QueryPlan,
        content: dict | None = None,
        only: Mapping[TrackRef, Sequence[Event]] | None = None,
    ) -> ToolResult:
        """One clip per track: its own span, what was measured and the captions of its chunks.

        `only` gives the events to state instead of the first ones of each track.
        """
        scope = self._scope(plan)
        zone, areas = self._zone(), self._area_names(scope)
        items, records = [], []
        for match in found:
            timeline = self.tracks.get(match.ref, scope)
            clip = None if timeline is None else self._clip(timeline, everyone, plan)
            if clip is not None:
                items.append(clip[0])
                records.append(
                    facts(clip[1], timeline.events, areas, zone)
                    if only is None
                    else facts(clip[1], only[match.ref], areas, zone, limit=MAX_TRACK_EVENTS)
                )
        return self._recorded(items, records, plan, content or {})

    def _clip(
        self, timeline: TrackTimeline, everyone: Sequence[Track], plan: QueryPlan
    ) -> tuple[EvidenceItem, Followed, list[CaptionedChunk]] | None:
        """The track as one citable clip, who else is in its footage, and its chunks.

        P08 tracks name no chunk. P11 stores every final chunk with its times, so the span
        finds them; without captions, the chunks of the track's events are used.
        """
        track, span = timeline.track, _within(timeline.track, plan.time_range)
        chunks = []
        if self.captions is not None:
            stored = self.captions.during(track.index_revision_id, span)
            chunks = chunks_showing(span, stored)
        chunk_ids = [c.chunk_id for c in chunks] or list(
            dict.fromkeys(chunk for event in timeline.events for chunk in event.chunk_ids)
        )
        if not chunk_ids:
            return None  # nothing to play or cite
        item = self._item(track, span, chunk_ids, main_captions(span, chunks))
        others = [
            t
            for t in everyone
            if t.video_id == track.video_id
            and t.track_id != track.track_id
            and chunks_showing(t, chunks)
        ]
        followed = Followed(track, tuple(others))
        known = self._followed.setdefault(evidence_key(item), [])
        if track.track_id not in [f.track.track_id for f in known]:
            known.append(followed)
        return item, followed, chunks

    def _recorded(
        self,
        items: list[EvidenceItem],
        records: list[tuple[str, ...]],
        plan: QueryPlan,
        content: dict,
    ) -> ToolResult:
        visible = {evidence_key(i) for i in self._visible(items, plan)}
        kept = [
            pair for pair in zip(items, records, strict=True) if evidence_key(pair[0]) in visible
        ]
        return ToolResult(
            content,
            tuple(item for item, _ in kept),
            records=tuple(record for _, record in kept),
        )

    def _item(
        self, track: Track, span: TimeRange, chunk_ids: list[str], caption: str | None
    ) -> EvidenceItem:
        return EvidenceItem(
            **_span(span),
            video_id=track.video_id,
            index_revision_id=track.index_revision_id,
            clip=ClipReference(
                producer_version=PRODUCER_VERSION,
                camera_id=track.camera_id,
                t_start_abs=span.t_start_abs,
                t_end_abs=span.t_end_abs,
                chunk_ids=chunk_ids,
            ),
            caption=caption,
        )

    def _chosen(self, ids: Sequence[str], evidence: Mapping[str, Citation]) -> dict[str, Followed]:
        """Tracks by the id of their clip. The caller reads them again in the current scope."""
        chosen = {}
        for evidence_id in dict.fromkeys(ids):
            clip = evidence.get(evidence_id)
            known = [] if clip is None else self._followed.get(evidence_key(clip), [])
            if not known:
                raise ToolError(
                    f"{evidence_id} is not a track. Use an id listed under tracks or returned "
                    "by search_tracks."
                )
            if len(known) > 1:
                raise ToolError(f"Several tracks share {evidence_id}: they cannot be told apart.")
            chosen[evidence_id] = known[0]
        return chosen

    def _event_filters(
        self,
        arguments: QueryEventsArguments | CountChosenTracksArguments | SequenceStep,
        event_types: set[EventType],
        scope: SearchScope,
    ) -> dict[str, Any]:
        """R03 filters by line, zone and duration, refused where they would count a false zero."""
        filters: dict[str, Any] = {}
        for kind, name, recorded in (
            ("line", arguments.line, LINE_EVENTS),
            ("zone", arguments.zone, ZONE_EVENTS),
        ):
            if name is not None:
                self._check_area(kind, name, scope)
                _check_recorded(event_types, recorded, f"with a {kind}")
                filters[f"{kind}_names"] = (name,)
        if seconds := getattr(arguments, "min_duration_seconds", None):
            _check_recorded(event_types, TIMED_EVENTS, "with a duration")
            filters["min_duration_seconds"] = seconds
        return filters

    def _check_area(self, kind: str, name: str, scope: SearchScope) -> None:
        """An unknown name matches no event: without this check it would count a false zero."""
        names = list(dict.fromkeys(a.name for a in self._areas(scope) if a.kind == kind))
        if name.casefold() in {n.strip().casefold() for n in names}:
            return
        known = f"Known: {', '.join(names[:MAX_AREAS])}." if names else f"There is no {kind} here."
        raise ToolError(f"No {kind} has this name. {known}")

    def _areas(self, scope: SearchScope) -> list[NamedArea]:
        events = self.ranker.search.events
        return [] if events is None else events.store.areas(scope)

    def _area_names(self, scope: SearchScope) -> dict[UUID, str]:
        return {area.area_id: area.name for area in self._areas(scope)}

    def _zone(self) -> ZoneInfo:
        planned = self.plan.time_range
        return ZoneInfo(planned.timezone if planned else self.default_timezone)

    # --- shared checks -----------------------------------------------------

    def _check_same_archive(self, plan: QueryPlan, before: SearchScope) -> None:
        if self._scope(plan).revision_ids != before.revision_ids:
            raise ToolError("The archive changed during the count. Call the tool again.")

    def _narrow(self, arguments: Narrowing) -> QueryPlan:
        """The plan restricted to the requested cameras and times; never wider."""
        changes: dict = {}
        if arguments.camera_ids:
            cameras = list(dict.fromkeys(arguments.camera_ids))
            if self.plan.camera_ids and not set(cameras) <= set(self.plan.camera_ids):
                raise ToolError("The question is limited to other cameras.")
            changes["camera_ids"] = cameras
        if arguments.t_start_abs:
            start, end = arguments.t_start_abs, arguments.t_end_abs
            planned = self.plan.time_range
            if planned:
                start, end = max(start, planned.t_start_abs), min(end, planned.t_end_abs)
                if end <= start:
                    raise ToolError("This period is outside the one asked about.")
            changes["time_range"] = QueryTimeRange(
                t_start_abs=start,
                t_end_abs=end,
                timezone=planned.timezone if planned else self.default_timezone,
            )
        return self.plan.model_copy(update=changes)

    def _summary_items(self, level: SummaryLevel, plan: QueryPlan) -> list[EvidenceItem]:
        scope = self._scope(plan)
        found = self.summaries.find(level, scope)
        # A summary reaching outside the period would describe events the user excluded.
        inside = [
            s
            for s in found
            if s.level == level
            and (scope.t_start_abs is None or s.t_start_abs >= scope.t_start_abs)
            and (scope.t_end_abs is None or s.t_end_abs <= scope.t_end_abs)
        ]
        items = [
            EvidenceItem(
                **_span(s),
                video_id=s.video_id,
                index_revision_id=s.index_revision_id,
                clip=ClipReference(
                    producer_version=PRODUCER_VERSION,
                    camera_id=s.camera_id,
                    t_start_abs=s.t_start_abs,
                    t_end_abs=s.t_end_abs,
                    chunk_ids=s.child_chunk_ids,
                ),
                caption=s.text,
            )
            for s in sorted(inside, key=lambda s: s.t_start_abs)
        ]
        return self._visible(items, plan)

    def _scope(self, plan: QueryPlan) -> SearchScope:
        scope = build_scope(self.caller, plan, self.catalogue())
        self._had_index = True
        return scope

    def _rank(
        self, plan: QueryPlan, filters: Mapping[str, Any] | None = None, by_track: bool = False
    ) -> tuple[RankedResults, dict[Retriever, str]]:
        """`filters` are R03 event filters that the plan cannot hold."""
        scope = self._scope(plan)
        # Tool counts keep the SQL count: R05 drops it only for the question's first ranking.
        ranker = replace(self.ranker, drop_blind_counts=False)
        events = ranker.search.events
        if events is not None and (filters or by_track):
            only = _FilteredEvents(events.store, filters=filters or {}, by_track=by_track)
            search = HybridSearch(events=only, limit=ranker.search.limit)
            ranker = replace(ranker, search=search)
        try:
            report = ranker.rank(self.query_id, plan, scope, self.catalogue())
        except RankingUnavailable as error:
            raise ToolError("Event counts are unavailable.") from error
        # R05 checked a snapshot taken before searching; check again now that it is done.
        visible = {evidence_key(i) for i in self._visible(evidence_from_ranked(report.results))}
        kept = [c for c in report.results.candidates if evidence_key(c) in visible]
        candidates = [c.model_copy(update={"rank": n}) for n, c in enumerate(kept, start=1)]
        results = report.results.model_copy(update={"candidates": candidates})
        self._remember(results)
        return results, report.skipped

    def _evidence(self, results: RankedResults) -> tuple[EvidenceItem, ...]:
        return tuple(evidence_from_ranked(results, self._captions(results)))

    def _visible(
        self, items: list[EvidenceItem], plan: QueryPlan | None = None
    ) -> list[EvidenceItem]:
        """Keep what R04 still allows now, after the search, model or VLM call finished."""
        if not items:
            return []
        catalogue = self.catalogue()
        scope = build_scope(self.caller, plan or self.plan, catalogue)
        kept = []
        for item in items:
            # filter_visible reads only identity and times; rank and retriever are unused.
            hit = RetrievalHit(
                **_span(item),
                retriever=Retriever.SQL_EVENTS,
                rank=1,
                score=0,
                video_id=item.video_id,
                camera_id=item.clip.camera_id,
                index_revision_id=item.index_revision_id,
                chunk_ids=item.clip.chunk_ids,
            )
            if filter_visible([hit], scope, catalogue).kept:
                kept.append(item)
        return kept

    def _known(self, evidence_id: str, evidence: Mapping[str, Citation]) -> Citation:
        clip = evidence.get(evidence_id)
        if clip is None:
            raise ToolError("Unknown evidence id. Use an id you were given, such as c1.")
        if not self._visible([clip]):
            raise ToolError("This clip is no longer available.")
        return clip

    def _window(self, candidate: RankedCandidate) -> TimeRange:
        """Grounding context, kept inside the planned period."""
        window = grounding_window(
            candidate, recording_end=self.recording_seconds.get(candidate.video_id)
        )
        return _within(window, self.plan.time_range)

    def _remember(self, results: RankedResults) -> None:
        for candidate in results.candidates:
            if candidate.summary_id is None:  # summaries are far too long to ground
                self._candidates[evidence_key(candidate)] = candidate

    def _captions(self, results: RankedResults) -> dict[UUID, str]:
        chunks: dict[UUID, list[str]] = {}
        for c in results.candidates:
            if c.summary_id is None:
                chunks.setdefault(c.index_revision_id, []).extend(c.clip.chunk_ids)
        texts = {
            (revision, chunk): text
            for revision, ids in chunks.items()
            if self.captions is not None
            for chunk, text in self.captions.captions(revision, list(dict.fromkeys(ids))).items()
        }
        found = {}
        for c in results.candidates:
            if c.summary_id is None:
                parts = [texts.get((c.index_revision_id, chunk)) for chunk in c.clip.chunk_ids]
                text = " ".join(part for part in parts if part)
            else:
                text = self._summary_text(c)
            if text:
                found[c.candidate_id] = text
        return found

    def _summary_text(self, candidate: RankedCandidate) -> str | None:
        if self.summaries is None:
            return None
        summary = self.summaries.get(candidate.index_revision_id, candidate.summary_id)
        # A clipped candidate no longer covers everything the summary describes.
        same = summary is not None and _span(summary) == _span(candidate)
        return summary.text if same else None


def _overlap(one: EvidenceItem, other: EvidenceItem) -> bool:
    return (
        one.video_id == other.video_id
        and one.t_start_abs < other.t_end_abs
        and other.t_start_abs < one.t_end_abs
    )


def _gaps(
    items: list[EvidenceItem], period: QueryTimeRange
) -> tuple[tuple[datetime, datetime], ...]:
    """Parts of the period that no item covers, whatever the camera. `items` is sorted."""
    gaps, covered = [], period.t_start_abs
    for item in items:
        if item.t_start_abs - covered >= MIN_GAP:
            gaps.append((covered, item.t_start_abs))
        covered = max(covered, item.t_end_abs)
    if period.t_end_abs - covered >= MIN_GAP:
        gaps.append((covered, period.t_end_abs))
    return tuple(gaps)


def _check_one_person(chosen: Mapping[str, Followed], listed: Mapping[str, Followed]) -> None:
    best = as_one_person(list(chosen), listed)
    if set(chosen) <= set(best):
        return
    looks = "; ".join(f"{i} is {look(listed[i].track)}" for i in sorted({*chosen, *best}))
    raise ToolError(
        f"These tracks are different people: {looks}. A caption describes everyone filmed "
        "together. If the question is about one person, call again with tracks "
        f"{json.dumps(best)} and the others in other_tracks. If it is about different people, "
        "call again with several_people true."
    )


def _sequence_note(same_track: bool, found: int, certain: int) -> str:
    """What the listed events do not show, said where the model reads them."""
    notes = []
    if same_track and not found:
        notes.append(
            "Nobody was seen doing all of it without leaving the view. Someone who left and came "
            "back is a new track: only same_track false finds both events."
        )
    if found and not same_track:
        notes.append("Different people may have done this: never say it is the same person.")
    if certain < found:
        notes.append(f"{found - certain} of them may be someone else: a colour is unknown.")
    if found > MAX_TRACKS:
        notes.append("Only the first ones are listed.")
    return " ".join(notes)


def _ref(seen: Track | Event) -> TrackRef:
    return TrackRef(seen.video_id, seen.track_id)


def _camera_time(plan: QueryPlan, scope: SearchScope) -> timedelta:
    """Length of the period on every camera of the scope; without a period, no limit."""
    period = plan.time_range
    if period is None:
        return timedelta.max
    cameras = min(len(scope.camera_ids), len(scope.revision_ids))
    return (period.t_end_abs - period.t_start_abs) * cameras


def _all_match(
    wanted: Sequence[Sequence[SubjectFilter]],
    match: TrackMatch,
    same: Callable[[SubjectFilter, Track], bool],
) -> bool:
    return all(any(same(subject, match.track) for subject in group) for group in wanted)


def _check_recorded(asked: set[EventType], recorded: set[EventType], what: str) -> None:
    if not asked <= recorded:
        names = ", ".join(sorted(e.value for e in recorded))
        raise ToolError(f"Only {names} are recorded {what}.")


def _within(span: TimeRange, period: QueryTimeRange | None) -> TimeRange:
    """The part of a span inside the asked period, on both clocks."""
    if period is None:
        return TimeRange(**_span(span))
    start = max(span.t_start_abs, period.t_start_abs)
    end = min(span.t_end_abs, period.t_end_abs)
    return TimeRange(
        t_start=span.t_start + (start - span.t_start_abs) / timedelta(seconds=1),
        t_end=span.t_end - (span.t_end_abs - end) / timedelta(seconds=1),
        t_start_abs=start,
        t_end_abs=end,
    )


def _span(record: TimeRange) -> dict:
    return {name: getattr(record, name) for name in TimeRange.model_fields}


def _variant(plan: QueryPlan, **changes: object) -> QueryPlan:
    """Same question and limits, another kind of lookup. Validated, unlike model_copy."""
    return QueryPlan.model_validate(
        {name: getattr(plan, name) for name in type(plan).model_fields} | changes
    )


def _check_text(text: str) -> None:
    if find_sensitive(text):
        raise ToolError(
            "Protected attributes and identification are not searchable. "
            "Describe visible clothing, carried objects, vehicles or places."
        )
