"""R01 query contracts: query plans, ranked candidates and grounded moments.

Version 1.0, owned by Boutheina (R01), frozen on 18 December 2026 together with the answer
contract agreed with Ons (R08/R11). Evidence reuses the P01 ClipReference.
These models define data only; no planner, retriever or grounding model runs here.
"""

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import (
    Contract,
    NonEmptyStr,
    TimeRange,
    Timestamp,
    unique,
    validate_chunk_video,
)
from recallcam_shared.contracts.enums import Colour, EventType, ObjectClass
from recallcam_shared.contracts.evidence import ClipReference

UnitFloat = Annotated[float, Field(ge=0, le=1)]
CARRIED_CLASSES = (ObjectClass.BACKPACK, ObjectClass.HANDBAG, ObjectClass.SUITCASE)
TIME_TOLERANCE_SECONDS = 0.001


class QueryRecord(Contract):
    """Independent query-side record. Versioned separately from processing v1."""

    schema_version: Literal["1.0"] = "1.0"
    producer_version: NonEmptyStr


class QuestionType(StrEnum):
    """Specification section 5.2."""

    MOMENT_LOOKUP = "Q1"
    COUNTING = "Q2"
    RANGE_SUMMARY = "Q3"
    EVENT_SEARCH = "Q4"
    CROSS_CAMERA = "Q5"
    YES_NO = "Q6"


class Aggregation(StrEnum):
    NONE = "none"
    COUNT = "count"
    SUMMARY = "summary"
    EXISTS = "exists"


class Retriever(StrEnum):
    DENSE_VISUAL = "dense_visual"
    DENSE_CAPTION = "dense_caption"
    DENSE_SUMMARY = "dense_summary"
    BM25 = "bm25"
    SQL_EVENTS = "sql_events"


class QueryErrorCode(StrEnum):
    INVALID_PLAN = "INVALID_PLAN"
    SENSITIVE_ATTRIBUTE = "SENSITIVE_ATTRIBUTE"
    UNRESOLVED_TIME = "UNRESOLVED_TIME"
    UNKNOWN_CAMERA = "UNKNOWN_CAMERA"
    NO_AUTHORIZED_SCOPE = "NO_AUTHORIZED_SCOPE"
    INDEX_UNAVAILABLE = "INDEX_UNAVAILABLE"


class GroundingMethod(StrEnum):
    BASELINE_SIMILARITY = "baseline_similarity"  # R06
    TRAINED = "trained"  # R07


class QueryTimeRange(Contract):
    """Absolute range resolved against the camera-day clock. End is exclusive."""

    t_start_abs: Timestamp
    t_end_abs: Timestamp
    timezone: NonEmptyStr
    expression: NonEmptyStr | None = None

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("timezone must be an IANA zone name") from error
        if self.t_end_abs <= self.t_start_abs:
            raise ValueError("Query time range end must follow start.")
        return self


class CarriedFilter(Contract):
    object_class: ObjectClass = Field(alias="class")
    colour: Colour | None = None

    @model_validator(mode="after")
    def carried_class(self) -> Self:
        if self.object_class not in CARRIED_CLASSES:
            raise ValueError("Carried filter must use a carried-object class.")
        return self


class SubjectFilter(Contract):
    """Visible appearance only (principle P1): class, clothing colours, carried objects."""

    object_class: ObjectClass = Field(alias="class")
    upper_colour: Colour | None = None
    lower_colour: Colour | None = None
    colour: Colour | None = None
    carried: list[CarriedFilter] = Field(default_factory=list)

    @model_validator(mode="after")
    def matching_attributes(self) -> Self:
        is_person = self.object_class == ObjectClass.PERSON
        if not is_person and (self.upper_colour or self.lower_colour or self.carried):
            raise ValueError("Clothing colours and carried objects apply to persons only.")
        if is_person and self.colour is not None:
            raise ValueError("Use upper_colour/lower_colour for persons.")
        return self


class QueryPlan(QueryRecord):
    question: NonEmptyStr
    language: Literal["en", "fr", "ar"]
    question_type: QuestionType
    camera_ids: list[UUID] = Field(default_factory=list)  # empty: every authorized camera
    time_range: QueryTimeRange | None = None
    subjects: list[SubjectFilter] = Field(default_factory=list)
    event_types: list[EventType] = Field(default_factory=list)
    actions: list[NonEmptyStr] = Field(default_factory=list)
    aggregation: Aggregation = Aggregation.NONE
    search_text: NonEmptyStr | None = None  # rewritten text for dense/BM25 search

    @model_validator(mode="after")
    def consistent_plan(self) -> Self:
        unique(self.camera_ids, "camera_ids")
        expected = {
            QuestionType.COUNTING: Aggregation.COUNT,
            QuestionType.RANGE_SUMMARY: Aggregation.SUMMARY,
            QuestionType.YES_NO: Aggregation.EXISTS,
        }.get(self.question_type, Aggregation.NONE)
        if self.aggregation != expected:
            raise ValueError(f"{self.question_type.value} needs aggregation '{expected.value}'.")
        if self.question_type == QuestionType.RANGE_SUMMARY and self.time_range is None:
            raise ValueError("A time-range summary needs a resolved time range.")
        if self.question_type == QuestionType.COUNTING and not (self.event_types or self.subjects):
            raise ValueError("A counting plan needs event types or subjects to count.")
        if self.question_type in (QuestionType.MOMENT_LOOKUP, QuestionType.EVENT_SEARCH) and not (
            self.subjects or self.event_types or self.actions or self.search_text
        ):
            raise ValueError("A search plan needs something to search for.")
        return self


class QueryRejection(QueryRecord):
    """Explicit planner failure; never answered with evidence."""

    question: NonEmptyStr
    language: Literal["en", "fr", "ar"]
    code: QueryErrorCode
    message: NonEmptyStr
    retryable: bool = False

    @model_validator(mode="after")
    def sensitive_not_retryable(self) -> Self:
        if self.code == QueryErrorCode.SENSITIVE_ATTRIBUTE and self.retryable:
            raise ValueError("Sensitive-attribute rejections cannot be retried by rephrasing.")
        return self


class RetrieverHit(Contract):
    retriever: Retriever
    rank: int = Field(ge=1)
    score: float


def _matches_clip(span: TimeRange, clip: ClipReference) -> None:
    if (span.t_start_abs, span.t_end_abs) != (clip.t_start_abs, clip.t_end_abs):
        raise ValueError("Absolute times must match the cited clip.")


class RankedCandidate(QueryRecord, TimeRange):
    """One fused candidate window. Relative times are seconds from recording start."""

    candidate_id: UUID
    rank: int = Field(ge=1)
    score: float = Field(ge=0)
    video_id: UUID
    index_revision_id: UUID
    clip: ClipReference
    found_by: list[RetrieverHit] = Field(min_length=1)
    event_ids: list[UUID] = Field(default_factory=list)
    summary_id: UUID | None = None
    verified: bool | None = None  # None until R10 inspection runs

    @model_validator(mode="after")
    def consistent_candidate(self) -> Self:
        _matches_clip(self, self.clip)
        for chunk in self.clip.chunk_ids:
            validate_chunk_video(chunk, self.video_id)
        unique([hit.retriever for hit in self.found_by], "found_by retrievers")
        unique(self.event_ids, "event_ids")
        return self


class RankedResults(QueryRecord):
    query_id: UUID
    plan: QueryPlan
    candidates: list[RankedCandidate] = Field(default_factory=list)
    count: int | None = Field(default=None, ge=0)  # SQL-derived for counting plans
    low_confidence: bool = False

    @model_validator(mode="after")
    def consistent_results(self) -> Self:
        ranks = [c.rank for c in self.candidates]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("Candidate ranks must be 1..n in list order.")
        scores = [c.score for c in self.candidates]
        if scores != sorted(scores, reverse=True):
            raise ValueError("Candidates must be ordered by descending score.")
        unique([c.candidate_id for c in self.candidates], "candidate_id")
        # A counting plan may have no count: none of its cameras can record the planned
        # events (R05 `unrecordable`), so a SQL count of 0 would say nothing.
        if self.count is not None and self.plan.aggregation != Aggregation.COUNT:
            raise ValueError("count belongs to counting plans only.")
        plan_cameras = set(self.plan.camera_ids)
        window = self.plan.time_range
        for candidate in self.candidates:
            if plan_cameras and candidate.clip.camera_id not in plan_cameras:
                raise ValueError("Candidate camera is outside the planned cameras.")
            if window and (
                candidate.t_start_abs < window.t_start_abs or candidate.t_end_abs > window.t_end_abs
            ):
                raise ValueError("Candidate falls outside the planned time range.")
        return self


class GroundedMoment(QueryRecord, TimeRange):
    """Moment inside a candidate window, in recording, window-relative and absolute time."""

    candidate_id: UUID
    video_id: UUID
    index_revision_id: UUID
    window: TimeRange
    offset_start: float = Field(ge=0)
    offset_end: float = Field(gt=0)
    clip: ClipReference
    score: UnitFloat
    method: GroundingMethod
    model_version: NonEmptyStr
    saliency: list[UnitFloat] | None = None

    @model_validator(mode="after")
    def inside_window(self) -> Self:
        _matches_clip(self, self.clip)
        for chunk in self.clip.chunk_ids:
            validate_chunk_video(chunk, self.video_id)
        if self.t_start < self.window.t_start or self.t_end > self.window.t_end:
            raise ValueError("Moment must lie inside its grounding window.")
        for offset, absolute in (
            (self.offset_start, self.t_start),
            (self.offset_end, self.t_end),
        ):
            if abs(offset - (absolute - self.window.t_start)) > TIME_TOLERANCE_SECONDS:
                raise ValueError("Window offsets must equal recording time minus window start.")
        return self
