"""Port between the R08 tool loop and the R09 tools."""

from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from recallcam_shared.contracts.answer import EvidenceItem


class ToolError(RuntimeError):
    """Expected tool failure. The message is shown to the model; keep internals out of it."""


@dataclass(frozen=True)
class ToolResult:
    """Facts for the model, plus the clips it may cite."""

    content: dict[str, Any] = field(default_factory=dict)  # JSON-serializable
    evidence: tuple[EvidenceItem, ...] = ()  # best first
    count: int | None = None  # SQL-derived counts only


class Tool(Protocol):
    """Build tools per query, already bound to the caller's R04 scope.

    `arguments` holds only what the model may choose; it must not be able to widen access.
    `run` must respect `timeout` (seconds left for the whole query).
    """

    name: str
    description: str
    arguments: type[BaseModel]

    def run(self, arguments: Any, *, timeout: float) -> ToolResult: ...
