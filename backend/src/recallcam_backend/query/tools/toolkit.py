"""R09 typed tools for one question, bound to the caller, the plan and the live catalogue.

Rules shared by every tool:
- The model can only narrow the question. Planned cameras, time range, subjects and event
  types always apply, whatever the model writes.
- Access is rebuilt from a fresh catalogue on each call, and results are re-checked after it.
- Free text written by the model passes the sensitive-attribute filter again.
- "Could not look" raises ToolError. Only a real search may return nothing.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from recallcam_backend.query.authorization import (
    AccessDenied,
    Caller,
    Catalogue,
    build_scope,
    filter_visible,
)
from recallcam_backend.query.planner import find_sensitive
from recallcam_backend.query.ranking import Ranker, RankingUnavailable, grounding_window
from recallcam_backend.query.retrieval import RetrievalHit, SearchScope, query_text
from recallcam_backend.query.tools.base import (
    Overview,
    Tool,
    ToolError,
    ToolResult,
    evidence_from_ranked,
    evidence_key,
)
from recallcam_backend.query.tools.ports import (
    CaptionStore,
    ClipInspector,
    Grounder,
    SummaryStore,
)
from recallcam_shared.contracts.answer import Citation, EvidenceItem
from recallcam_shared.contracts.common import NonEmptyStr, TimeRange
from recallcam_shared.contracts.enums import EventType, SummaryLevel
from recallcam_shared.contracts.evidence import ClipReference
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

PRODUCER_VERSION = "r09-tools/0.1"
TEXT_RETRIEVERS = (Retriever.DENSE_CAPTION, Retriever.DENSE_VISUAL, Retriever.BM25)
NOT_CONFIGURED = "not configured"
MAX_SUMMARIES = 24
SUMMARY_LEVELS = (SummaryLevel.TEN_MINUTES, SummaryLevel.HOUR, SummaryLevel.DAY)
MIN_GAP = timedelta(minutes=1)
MAX_INSPECTION_SECONDS = 150.0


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
class Toolkit:
    """One scoped toolkit per question; every schema is available, even with no archive."""

    query_id: UUID
    plan: QueryPlan
    caller: Caller
    catalogue: Callable[[], Catalogue]  # reads current database state at each call
    ranker: Ranker
    default_timezone: str
    captions: CaptionStore | None = None
    summaries: SummaryStore | None = None
    grounder: Grounder | None = None
    inspector: ClipInspector | None = None
    recording_seconds: Mapping[UUID, float] = field(default_factory=dict)
    _candidates: dict[tuple, RankedCandidate] = field(default_factory=dict, init=False)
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
        results, _ = self._rank(counting)
        if self._scope(counting).revision_ids != before.revision_ids:
            raise ToolError("The archive changed during the count. Call the tool again.")
        content = {
            "event_types": [e.value for e in event_types],
            "subjects": [s.model_dump(mode="json", exclude_none=True) for s in subjects],
            "clips_shown": len(results.candidates),
        }
        if counting.time_range:
            content["t_start_abs"] = counting.time_range.t_start_abs.isoformat()
            content["t_end_abs"] = counting.time_range.t_end_abs.isoformat()
        return ToolResult(content, self._evidence(results), count=results.count)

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

    # --- shared checks -----------------------------------------------------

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

    def _rank(self, plan: QueryPlan) -> tuple[RankedResults, dict[Retriever, str]]:
        scope = self._scope(plan)
        try:
            report = self.ranker.rank(self.query_id, plan, scope, self.catalogue())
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
        planned = self.plan.time_range
        if planned is None:
            return window
        start = max(window.t_start_abs, planned.t_start_abs)
        end = min(window.t_end_abs, planned.t_end_abs)
        return TimeRange(
            t_start=window.t_start + (start - window.t_start_abs) / timedelta(seconds=1),
            t_end=window.t_end - (window.t_end_abs - end) / timedelta(seconds=1),
            t_start_abs=start,
            t_end_abs=end,
        )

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
