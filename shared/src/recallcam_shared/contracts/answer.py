"""R08 answer contract: normalized answers, citations and tool-call trace.

Version 1.0, frozen on 18 December 2026 by Boutheina (R01) and Ons (R08/R11). It follows the
specification's section 8.2 and cites the P01 ClipReference. Changes need both owners.
"""

import re
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import (
    Contract,
    NonEmptyStr,
    TimeRange,
    unique,
    validate_chunk_video,
)
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.query import (
    Aggregation,
    QueryPlan,
    QueryRecord,
    Retriever,
    UnitFloat,
)

CITATION_MARKER = re.compile(r"\[(c\d+)\]")


class AnswerStatus(StrEnum):
    ANSWERED = "ANSWERED"
    NOT_FOUND = "NOT_FOUND"  # a search ran and the evidence does not support an answer
    EVIDENCE_ONLY = "EVIDENCE_ONLY"  # generation failed; retrieved clips are still usable
    FAILED = "FAILED"  # no conclusion can be drawn; never means "nothing happened"


class AnswerFailure(StrEnum):
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_ERROR = "LLM_ERROR"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    INVALID_ANSWER = "INVALID_ANSWER"


class ToolOutcome(StrEnum):
    OK = "ok"
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_ARGUMENTS = "invalid_arguments"
    FAILED = "failed"
    BUDGET_EXHAUSTED = "budget_exhausted"


class EvidenceItem(TimeRange):
    """One retrieved clip. Relative times are seconds from recording start, for the player."""

    video_id: UUID
    index_revision_id: UUID
    clip: ClipReference
    score: float | None = Field(default=None, ge=0)  # None for direct lookups, not ranked
    found_by: list[Retriever] = Field(default_factory=list)
    verified: bool | None = None  # None until R10 inspection runs
    caption: NonEmptyStr | None = None
    candidate_id: UUID | None = None  # the R05 RankedCandidate it comes from, if any

    @model_validator(mode="after")
    def matches_clip(self) -> Self:
        if (self.t_start_abs, self.t_end_abs) != (self.clip.t_start_abs, self.clip.t_end_abs):
            raise ValueError("Absolute times must match the cited clip.")
        for chunk in self.clip.chunk_ids:
            validate_chunk_video(chunk, self.video_id)
        unique(self.found_by, "found_by")
        return self


class Citation(EvidenceItem):
    id: str = Field(pattern=r"^c[1-9]\d*$")


class ToolTrace(Contract):
    """What ran, for audit (R13). `arguments` is the model's raw text."""

    name: NonEmptyStr
    arguments: str
    outcome: ToolOutcome
    evidence_ids: list[str] = Field(default_factory=list)
    count: int | None = Field(default=None, ge=0)  # SQL-derived counts only
    latency_ms: int = Field(ge=0)


class Answer(QueryRecord):
    query_id: UUID
    plan: QueryPlan
    status: AnswerStatus
    text: NonEmptyStr
    citations: list[Citation] = Field(default_factory=list)  # cited by text markers
    other_evidence: list[Citation] = Field(default_factory=list)  # retrieved, not cited
    confidence: UnitFloat | None = None  # None until R11 calibrates it
    count: int | None = Field(default=None, ge=0)  # SQL count of a counting (Q2) plan
    failure: AnswerFailure | None = None
    tool_calls: list[ToolTrace] = Field(default_factory=list)
    model: NonEmptyStr | None = None  # None when the LLM never replied
    prompt_version: NonEmptyStr
    latency_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def consistent_answer(self) -> Self:
        unique([c.id for c in [*self.citations, *self.other_evidence]], "citation ids")
        if set(CITATION_MARKER.findall(self.text)) != {c.id for c in self.citations}:
            raise ValueError("Citations must be exactly the clips marked in the text.")
        if (self.status == AnswerStatus.ANSWERED) != bool(self.citations):
            raise ValueError("Answered text needs citations; other statuses carry none.")
        degraded = self.status in (AnswerStatus.EVIDENCE_ONLY, AnswerStatus.FAILED)
        if degraded != (self.failure is not None):
            raise ValueError("Degraded answers, and only those, need a failure code.")
        if self.status == AnswerStatus.EVIDENCE_ONLY and not self.other_evidence:
            raise ValueError("An evidence-only answer needs evidence.")
        counting = self.plan.aggregation == Aggregation.COUNT
        if self.count is not None and not counting:
            raise ValueError("count is only for counting plans.")
        if counting and self.status == AnswerStatus.ANSWERED and self.count is None:
            raise ValueError("An answered counting question needs its count.")
        if self.status == AnswerStatus.NOT_FOUND and self.count:
            raise ValueError("Nothing found cannot come with a positive count.")
        return self
