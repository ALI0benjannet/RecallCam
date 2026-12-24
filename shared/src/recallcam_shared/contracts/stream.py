"""R12 chat stream events: what the browser may see while a question runs.

Version 1.0, agreed by Boutheina (R01) and Ons (R08/R12) on 19 December 2026. Each NDJSON
line of `POST /api/queries` is one event. `stream_version` is separate from the 1.0 data
contracts: it follows the interface and may change more often. Events carry no raw tool
arguments, SQL, storage paths, model reasoning or unchecked text.
"""

import re
from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, TypeAdapter, model_validator

from recallcam_shared.contracts.answer import CITATION_MARKER, Answer, AnswerFailure, ToolTrace
from recallcam_shared.contracts.common import Contract, NonEmptyStr
from recallcam_shared.contracts.query import QueryErrorCode, QueryRejection

STREAM_VERSION = "1.0"
CITATION_ID = re.compile(r"^c[1-9]\d*$")


class Step(StrEnum):
    """What the interface may show while the user waits."""

    PLANNING = "planning"
    SEARCHING = "searching"
    WRITING = "writing"
    LOOKING_CLOSER = "looking_closer"
    CORRECTING = "correcting"


class ToolState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"  # the call finished; it may have found nothing
    FAILED = "failed"
    CANCELLED = "cancelled"


class ToolKey(StrEnum):
    """Stable key of a tool card. The page shows it in the question's language."""

    SEARCH = "search"
    EVENTS = "events"
    TRACKS = "tracks"
    SUMMARY = "summary"
    MOMENT = "moment"
    INSPECT = "inspect"
    OTHER = "other"


TOOL_KEYS = {
    "search_chunks": ToolKey.SEARCH,
    "query_events": ToolKey.EVENTS,
    "find_sequence": ToolKey.EVENTS,
    "search_tracks": ToolKey.TRACKS,
    "count_chosen_tracks": ToolKey.EVENTS,
    "get_track": ToolKey.TRACKS,
    "get_summary": ToolKey.SUMMARY,
    "ground_moment": ToolKey.MOMENT,
    "inspect_clip": ToolKey.INSPECT,
}


def tool_key(name: str) -> ToolKey:
    return TOOL_KEYS.get(name, ToolKey.OTHER)


class StreamErrorCode(StrEnum):
    """Errors that are neither an answer failure nor a planner rejection."""

    EVIDENCE_DELETED = "EVIDENCE_DELETED"  # a recording was deleted during the question
    INTERNAL_ERROR = "INTERNAL_ERROR"


class PublicAnswer(Answer):
    """Answer 1.0 as the browser sees it: the tool-call audit trace stays on the server."""

    tool_calls: list[ToolTrace] = Field(default_factory=list, max_length=0, exclude=True)


class Recording(Contract):
    """Name, clock and thumbnail of a recording behind a clip. Playback is authorized apart."""

    title: NonEmptyStr
    camera_name: NonEmptyStr
    timezone: NonEmptyStr
    thumbnail_url: str | None = None


class StreamEvent(Contract):
    """Common envelope. `seq` grows by one per line of a question; `query_id` names it."""

    stream_version: Literal["1.0"] = "1.0"
    query_id: UUID
    seq: int = Field(ge=0)


class ProgressEvent(StreamEvent):
    type: Literal["progress"] = "progress"
    step: Step
    # Known once the question is understood (from `searching`); used to translate cards.
    language: Literal["en", "fr", "ar"] | None = None


class ToolEvent(StreamEvent):
    """One tool card. The same `call_id` moves from running to a final state."""

    type: Literal["tool"] = "tool"
    call_id: NonEmptyStr
    tool: ToolKey
    state: ToolState
    found: int | None = Field(default=None, ge=0)  # clips returned, only once completed

    @model_validator(mode="after")
    def found_when_completed(self) -> Self:
        if (self.state == ToolState.COMPLETED) != (self.found is not None):
            raise ValueError("found is given exactly when the call is completed.")
        return self


class TextEvent(StreamEvent):
    """Checked text to append to answer `version`. `citations` are the markers it uses."""

    type: Literal["text"] = "text"
    version: int = Field(ge=1)
    delta: NonEmptyStr
    citations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def citations_match_text(self) -> Self:
        if any(not CITATION_ID.match(c) for c in self.citations):
            raise ValueError("Citations are written c1, c2, ...")
        if len(set(self.citations)) != len(self.citations):
            raise ValueError("A citation is listed once.")
        if set(self.citations) != set(CITATION_MARKER.findall(self.delta)):
            raise ValueError("Citations must be exactly the markers in the text.")
        return self


class ResetEvent(StreamEvent):
    """Remove all text of earlier versions; text of `version` follows, or the final outcome."""

    type: Literal["reset"] = "reset"
    version: int = Field(ge=2)


class AnswerEvent(StreamEvent):
    """Final: the checked answer replaces any streamed text."""

    type: Literal["answer"] = "answer"
    answer: PublicAnswer
    recordings: dict[UUID, Recording] = Field(default_factory=dict)


class RejectionEvent(StreamEvent):
    """Final: the question was refused before any search."""

    type: Literal["rejection"] = "rejection"
    rejection: QueryRejection


class ErrorEvent(StreamEvent):
    """Final: no answer. `code` lets the page react without reading `message`."""

    type: Literal["error"] = "error"
    code: AnswerFailure | QueryErrorCode | StreamErrorCode
    message: NonEmptyStr


class CancelledEvent(StreamEvent):
    """Final: the question was stopped. Text already shown stays marked incomplete."""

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


def validate_stream(events: Iterable[dict | StreamEvent]) -> list[StreamEvent]:
    """Check one whole question's stream, for tests and fixtures. Raises ValueError.

    Rules: `seq` runs from 0 without a gap; one `query_id`; exactly one final event, last;
    text belongs to the current version, which starts at 1 and grows by one per reset;
    a tool card keeps its key and never leaves a final state.
    """
    checked = [e if isinstance(e, StreamEvent) else STREAM_EVENT.validate_python(e) for e in events]
    if not checked:
        raise ValueError("A stream has at least its final event.")
    if [e.seq for e in checked] != list(range(len(checked))):
        raise ValueError("seq must run from 0 without a gap or repeat.")
    if len({e.query_id for e in checked}) != 1:
        raise ValueError("A stream belongs to one question.")
    finals = [i for i, e in enumerate(checked) if e.type in TERMINAL]
    if finals != [len(checked) - 1]:
        raise ValueError("Exactly one final event, and it comes last.")
    version, cards = 1, {}
    for event in checked:
        if isinstance(event, ResetEvent):
            if event.version != version + 1:
                raise ValueError("A reset moves to the next version.")
            version = event.version
        elif isinstance(event, TextEvent) and event.version != version:
            raise ValueError("Text must belong to the current version.")
        elif isinstance(event, ToolEvent):
            previous = cards.get(event.call_id)
            if previous and (previous.tool != event.tool or previous.state != ToolState.RUNNING):
                raise ValueError("A tool card keeps its key and ends once.")
            cards[event.call_id] = event
    return checked
