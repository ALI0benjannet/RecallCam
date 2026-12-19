"""R12 chat stream events: what the browser may see while a question runs.

Draft 0.1, proposed by Ons (R08/R12) for agreement with Boutheina (R01). Each NDJSON line of
`POST /api/queries` is one event. Events carry public labels only: no raw tool arguments,
SQL, storage paths, model reasoning or unchecked text.
"""

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter

from recallcam_shared.contracts.common import Contract, NonEmptyStr

STREAM_VERSION = "0.1"


class ToolState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"  # the call finished; it may have found nothing
    FAILED = "failed"
    CANCELLED = "cancelled"


# Public label of each R09 tool, shown on its card. Unknown names get a neutral label.
TOOL_LABELS = {
    "search_chunks": "Searching recordings",
    "query_events": "Checking events",
    "get_summary": "Reading summaries",
    "ground_moment": "Locating the moment",
    "inspect_clip": "Inspecting a clip",
}
OTHER_TOOL_LABEL = "Looking up"


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name, OTHER_TOOL_LABEL)


class StreamEvent(Contract):
    """Common envelope. `seq` grows by one per line of a question; `query_id` names it."""

    stream_version: Literal["0.1"] = "0.1"
    query_id: UUID
    seq: int = Field(ge=0)


class ProgressEvent(StreamEvent):
    type: Literal["progress"] = "progress"
    step: NonEmptyStr  # planning, searching, writing, looking_closer, correcting


class ToolEvent(StreamEvent):
    """One tool card. The same `call_id` moves from running to a final state."""

    type: Literal["tool"] = "tool"
    call_id: NonEmptyStr
    label: NonEmptyStr
    state: ToolState
    found: int | None = Field(default=None, ge=0)  # clips returned, once completed


class TextEvent(StreamEvent):
    """Checked text to append to answer `version`. `citations` are the markers it uses."""

    type: Literal["text"] = "text"
    version: int = Field(ge=1)
    delta: NonEmptyStr
    citations: list[str] = Field(default_factory=list)


class ResetEvent(StreamEvent):
    """Remove all text of earlier versions; text of `version` follows, or the final outcome."""

    type: Literal["reset"] = "reset"
    version: int = Field(ge=1)


class AnswerEvent(StreamEvent):
    """Terminal: the checked answer replaces any streamed text."""

    type: Literal["answer"] = "answer"
    answer: dict  # Answer 1.0, without audit-only fields
    recordings: dict


class RejectionEvent(StreamEvent):
    type: Literal["rejection"] = "rejection"
    rejection: dict  # QueryRejection 1.0


class ErrorEvent(StreamEvent):
    type: Literal["error"] = "error"
    message: NonEmptyStr


class CancelledEvent(StreamEvent):
    """Terminal: the question was stopped. Text already shown stays marked incomplete."""

    type: Literal["cancelled"] = "cancelled"
    message: NonEmptyStr


TERMINAL = ("answer", "rejection", "error", "cancelled")
AnyStreamEvent = Annotated[
    ProgressEvent
    | ToolEvent
    | TextEvent
    | ResetEvent
    | AnswerEvent
    | RejectionEvent
    | ErrorEvent
    | CancelledEvent,
    Field(discriminator="type"),
]
STREAM_EVENT = TypeAdapter(AnyStreamEvent)
