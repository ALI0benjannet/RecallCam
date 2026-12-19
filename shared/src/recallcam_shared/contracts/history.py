"""R13 API records: question history, feedback and evidence export."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["correct", "wrong"]
ClipId = Annotated[str, Field(pattern=r"^c[1-9]\d*$", max_length=16)]


class QuestionSummary(BaseModel):
    query_id: UUID
    asked_at: datetime
    user_name: str
    purpose: str
    question: str
    status: str
    clip_count: int
    evidence_removed: bool


class QuestionPage(BaseModel):
    items: list[QuestionSummary]
    total: int
    page: int
    page_size: int


class ToolCallRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    arguments: str
    outcome: str
    evidence_ids: list[str]
    count: int | None
    latency_ms: int


class QuestionDetail(QuestionSummary):
    # The final line of the R12 stream, rebuilt from the records. None while unfinished.
    outcome: dict | None
    feedback: dict[str, Verdict]  # the caller's own verdicts, by target
    tool_calls: list[ToolCallRead] | None  # only with audit:read


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Literal["answer"] | ClipId
    verdict: Verdict | None  # None withdraws it


class ExportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clip_ids: list[ClipId] | None = Field(default=None, min_length=1, max_length=20)
