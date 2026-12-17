"""R08 bounded tool-calling loop: plan and evidence -> normalized Answer.

The model proposes tool calls and text. This module decides what runs, numbers the
evidence, enforces the limits and turns every failure into an explicit status. Sentence
level citation checks, count checks and calibrated confidence belong to R11.
"""

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Protocol, Self
from uuid import UUID

from pydantic import ValidationError

from recallcam_backend.query.tools import Tool, ToolError, ToolResult
from recallcam_shared.contracts.answer import (
    CITATION_MARKER,
    Answer,
    AnswerFailure,
    AnswerStatus,
    Citation,
    EvidenceItem,
    ToolOutcome,
    ToolTrace,
)
from recallcam_shared.contracts.query import QueryPlan, RankedResults
from recallcam_shared.inference.llm import (
    ChatMessage,
    LLMError,
    LLMErrorCode,
    LLMReply,
    ToolCall,
    ToolSpec,
)
from recallcam_shared.settings import Settings

logger = logging.getLogger(__name__)

PROMPT_VERSION = "answer_agent.v0.1"
PRODUCER_VERSION = "r08-agent/0.1"
PROMPT_PATH = Path(__file__).resolve().parents[4] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"
ABSTAIN = "NOT_FOUND"
MAX_TOOL_RESULT_CHARS = 12_000
_MARKER_GROUP = re.compile(r"\[\s*(c\d+(?:\s*[,;]\s*c\d+)+)\s*\]")

MESSAGES = {
    AnswerStatus.NOT_FOUND: {
        "en": "No matching evidence found in the indexed period.",
        "fr": "Aucune preuve correspondante trouvée dans la période indexée.",
        "ar": "لم يتم العثور على أدلة مطابقة في الفترة المفهرسة.",
    },
    AnswerStatus.EVIDENCE_ONLY: {
        "en": "I could not write a reliable answer. Here are the clips that were found.",
        "fr": "Je n'ai pas pu rédiger une réponse fiable. Voici les extraits trouvés.",
        "ar": "لم أتمكن من كتابة إجابة موثوقة. هذه هي المقاطع التي تم العثور عليها.",
    },
    AnswerStatus.FAILED: {
        "en": "The question could not be processed. This does not mean that nothing happened. "
        "Please try again.",
        "fr": "La question n'a pas pu être traitée. Cela ne signifie pas qu'il ne s'est rien "
        "passé. Veuillez réessayer.",
        "ar": "تعذّرت معالجة السؤال. هذا لا يعني أنه لم يحدث شيء. يرجى المحاولة مرة أخرى.",
    },
}


class ChatLLM(Protocol):
    def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        timeout: float | None = None,
    ) -> LLMReply: ...


@dataclass(frozen=True)
class AgentLimits:
    max_tool_calls: int = 6
    deadline_seconds: float = 60.0
    max_corrections: int = 1  # extra turns granted to fix an invalid final answer

    def __post_init__(self) -> None:
        if self.max_tool_calls < 0 or self.max_corrections < 0 or self.deadline_seconds <= 0:
            raise ValueError("Agent limits must be non-negative, with a positive deadline.")

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            max_tool_calls=settings.query_max_tool_calls,
            deadline_seconds=settings.query_deadline_seconds,
        )


class _Failure(Exception):
    def __init__(self, code: AnswerFailure) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass
class _Run:
    """State of one question."""

    deadline: float
    evidence: dict[tuple, Citation] = field(default_factory=dict)
    trace: list[ToolTrace] = field(default_factory=list)
    searched: bool = False  # something was really looked up, so abstaining is meaningful
    model: str | None = None

    def add(self, items: Sequence[EvidenceItem]) -> list[Citation]:
        """Number new clips; a clip seen again keeps its id and gains later verification."""
        added: dict[str, Citation] = {}
        for item in items:
            key = (item.video_id, item.index_revision_id, item.t_start, item.t_end)
            known = self.evidence.get(key)
            if known is None:
                known = Citation.model_validate(
                    item.model_dump() | {"id": f"c{len(self.evidence) + 1}"}
                )
            else:
                changes = {
                    "found_by": list(dict.fromkeys([*known.found_by, *item.found_by])),
                    "caption": known.caption or item.caption,
                }
                if item.verified is not None:
                    changes["verified"] = item.verified
                known = known.model_copy(update=changes)
            self.evidence[key] = known
            added[known.id] = known
        return list(added.values())


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def evidence_from_ranked(results: RankedResults) -> list[EvidenceItem]:
    return [
        EvidenceItem(
            t_start=c.t_start,
            t_end=c.t_end,
            t_start_abs=c.t_start_abs,
            t_end_abs=c.t_end_abs,
            video_id=c.video_id,
            index_revision_id=c.index_revision_id,
            clip=c.clip,
            score=c.score,
            found_by=[hit.retriever for hit in c.found_by],
            verified=c.verified,
        )
        for c in results.candidates
    ]


class AnswerAgent:
    def __init__(
        self,
        llm: ChatLLM,
        *,
        limits: AgentLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.llm = llm
        self.limits = limits or AgentLimits()
        self.clock = clock

    def answer(
        self,
        query_id: UUID,
        plan: QueryPlan,
        tools: Sequence[Tool] = (),
        ranked: RankedResults | None = None,
    ) -> Answer:
        """Answer from `ranked` (R05) and any extra evidence the model fetches with `tools`.

        With no tools this is the specification's single-call baseline.
        """
        by_name = {tool.name: tool for tool in tools}
        if len(by_name) != len(tools):
            raise ValueError("Tool names must be unique.")
        started = self.clock()
        run = _Run(deadline=started + self.limits.deadline_seconds)
        if ranked is not None:
            if ranked.query_id != query_id or ranked.plan != plan:
                raise ValueError("Ranked results must belong to this query and plan.")
            run.searched = True
            run.add(evidence_from_ranked(ranked))

        failure = None
        try:
            status, text = self._loop(plan, by_name, ranked, run)
        except _Failure as error:
            failure = error.code
            status = AnswerStatus.EVIDENCE_ONLY if run.evidence else AnswerStatus.FAILED
            text = MESSAGES[status][plan.language]

        cited = set(CITATION_MARKER.findall(text))
        evidence = list(run.evidence.values())
        return Answer(
            producer_version=PRODUCER_VERSION,
            query_id=query_id,
            plan=plan,
            status=status,
            text=text,
            citations=[c for c in evidence if c.id in cited],
            other_evidence=[c for c in evidence if c.id not in cited],
            failure=failure,
            tool_calls=run.trace,
            model=run.model,
            prompt_version=PROMPT_VERSION,
            latency_ms=self._elapsed_ms(started),
        )

    def _loop(
        self, plan: QueryPlan, tools: dict[str, Tool], ranked: RankedResults | None, run: _Run
    ) -> tuple[AnswerStatus, str]:
        messages = [
            ChatMessage("system", system_prompt()),
            ChatMessage("user", _question_message(plan, ranked, list(run.evidence.values()))),
        ]
        specs = [
            ToolSpec(tool.name, tool.description, tool.arguments.model_json_schema())
            for tool in tools.values()
        ]
        corrections = 0
        while True:
            # Every requested call is traced, even a refused one, so the loop terminates.
            can_call = bool(specs) and len(run.trace) < self.limits.max_tool_calls
            reply = self._ask(messages, specs if can_call else None, run)
            if reply.tool_calls and can_call:
                messages.append(ChatMessage("assistant", reply.text, reply.tool_calls))
                for call in reply.tool_calls:
                    content = self._call_tool(call, tools, run)
                    messages.append(ChatMessage("tool", content, tool_call_id=call.call_id))
                continue

            text = _normalize_markers(reply.text)
            problem = _problem(text, run)
            if problem is None:
                if _abstains(text):
                    return AnswerStatus.NOT_FOUND, MESSAGES[AnswerStatus.NOT_FOUND][plan.language]
                return AnswerStatus.ANSWERED, text
            if corrections >= self.limits.max_corrections:
                raise _Failure(AnswerFailure.INVALID_ANSWER)
            corrections += 1
            messages.append(ChatMessage("assistant", reply.text))
            messages.append(ChatMessage("user", problem))

    def _ask(
        self, messages: list[ChatMessage], specs: list[ToolSpec] | None, run: _Run
    ) -> LLMReply:
        remaining = run.deadline - self.clock()
        if remaining <= 0:
            raise _Failure(AnswerFailure.DEADLINE_EXCEEDED)
        try:
            reply = self.llm.chat(messages, tools=specs, timeout=remaining)
        except LLMError as error:
            logger.warning("LLM call failed: %s (%s)", error, error.code.value)
            if self.clock() >= run.deadline:
                code = AnswerFailure.DEADLINE_EXCEEDED
            elif error.code in (LLMErrorCode.UNAVAILABLE, LLMErrorCode.TIMEOUT):
                code = AnswerFailure.LLM_UNAVAILABLE
            else:
                code = AnswerFailure.LLM_ERROR
            raise _Failure(code) from error
        run.model = reply.model
        return reply

    def _call_tool(self, call: ToolCall, tools: dict[str, Tool], run: _Run) -> str:
        started = self.clock()
        result, citations = None, []
        if len(run.trace) >= self.limits.max_tool_calls:
            outcome, error = ToolOutcome.BUDGET_EXHAUSTED, "Tool budget exhausted. Answer now."
        elif (remaining := run.deadline - started) <= 0:
            raise _Failure(AnswerFailure.DEADLINE_EXCEEDED)
        else:
            outcome, error, result = self._execute(call, tools, remaining)
            if result is not None:
                run.searched = True
                citations = run.add(result.evidence)
        run.trace.append(
            ToolTrace(
                name=call.name.strip() or "unnamed",
                arguments=call.arguments,
                outcome=outcome,
                evidence_ids=[c.id for c in citations],
                count=result.count if result else None,
                latency_ms=self._elapsed_ms(started),
            )
        )
        if result is None:
            return json.dumps({"error": error}, ensure_ascii=False)
        return _tool_message(result, citations)

    @staticmethod
    def _execute(
        call: ToolCall, tools: dict[str, Tool], remaining: float
    ) -> tuple[ToolOutcome, str, ToolResult | None]:
        tool = tools.get(call.name)
        if tool is None:
            return ToolOutcome.UNKNOWN_TOOL, f"Unknown tool. Available: {sorted(tools)}", None
        try:
            arguments = tool.arguments.model_validate_json(call.arguments)
        except ValidationError as error:
            details = [
                {"field": ".".join(map(str, e["loc"])), "problem": e["msg"]}
                for e in error.errors(include_url=False)[:5]
            ]
            return ToolOutcome.INVALID_ARGUMENTS, f"Invalid arguments: {details}", None
        try:
            return ToolOutcome.OK, "", tool.run(arguments, timeout=remaining)
        except ToolError as error:
            return ToolOutcome.FAILED, str(error), None
        except Exception:
            # One broken tool must not lose the evidence already found by the others.
            logger.exception("Tool %s failed unexpectedly", call.name)
            return ToolOutcome.FAILED, "The tool failed.", None

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self.clock() - started) * 1000))


def _evidence_view(citation: Citation) -> dict:
    view = {
        "id": citation.id,
        "camera_id": str(citation.clip.camera_id),
        "video_id": str(citation.video_id),
        "t_start_abs": citation.t_start_abs.isoformat(),
        "t_end_abs": citation.t_end_abs.isoformat(),
        "score": round(citation.score, 4),
        "caption": citation.caption,
        "verified": citation.verified,
    }
    return {key: value for key, value in view.items() if value is not None}


def _question_message(
    plan: QueryPlan, ranked: RankedResults | None, evidence: list[Citation]
) -> str:
    message: dict = {
        "question": plan.question,
        "language": plan.language,
        "plan": plan.model_dump(
            mode="json",
            exclude_none=True,
            exclude={"question", "language", "schema_version", "producer_version"},
        ),
        "evidence": [_evidence_view(c) for c in evidence],
    }
    if ranked is not None and ranked.count is not None:
        message["sql_count"] = ranked.count
    return json.dumps(message, ensure_ascii=False)


def _tool_message(result: ToolResult, citations: list[Citation]) -> str:
    message: dict = {"evidence": [_evidence_view(c) for c in citations]}
    if result.content:
        message["result"] = result.content
    if result.count is not None:
        message["count"] = result.count
    text = json.dumps(message, ensure_ascii=False, default=str)
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    # Keep whole clips, best first, rather than cutting JSON in the middle.
    message.pop("result", None)
    message["note"] = "Result too large: some content was omitted. Narrow the request."
    text = json.dumps(message, ensure_ascii=False)
    while message["evidence"] and len(text) > MAX_TOOL_RESULT_CHARS:
        message["evidence"].pop()
        text = json.dumps(message, ensure_ascii=False)
    return text


def _normalize_markers(text: str) -> str:
    """Turn "[c1, c2]" into "[c1][c2]"."""
    return _MARKER_GROUP.sub(
        lambda match: "".join(f"[{cid}]" for cid in re.findall(r"c\d+", match.group(1))), text
    ).strip()


def _abstains(text: str) -> bool:
    return text.strip(" .`\"'*") == ABSTAIN


def _problem(text: str, run: _Run) -> str | None:
    """Explain to the model why its final text cannot be shown, or return None."""
    if _abstains(text):
        if run.searched:
            return None
        return f"No search has succeeded yet, so {ABSTAIN} is not justified. Search first."
    cited = set(CITATION_MARKER.findall(text))
    unknown = sorted(cited - {c.id for c in run.evidence.values()})
    if unknown:
        return f"These evidence ids do not exist: {unknown}. Cite only ids you were given."
    if not cited:
        return f"The answer cites no evidence. Cite ids such as [c1], or reply {ABSTAIN}."
    return None
