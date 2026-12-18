"""R08 bounded tool-calling loop: plan and evidence -> normalized Answer.

The model proposes tool calls and text. This module decides what runs, numbers the
evidence, enforces the limits and turns every failure into an explicit status. R11 checks
the text (`faithfulness`) and scores the cited evidence (`calibration`).
"""

import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Protocol, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from recallcam_backend.query.calibration import Calibration, Signals
from recallcam_backend.query.faithfulness import CountFact, Facts, review, tidy
from recallcam_backend.query.tools.base import (
    Overview,
    Tool,
    ToolError,
    ToolResult,
    evidence_from_ranked,
    evidence_key,
)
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
from recallcam_shared.contracts.query import Aggregation, QueryPlan, QuestionType, RankedResults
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

PROMPT_VERSION = "answer_agent.v0.2"
PRODUCER_VERSION = "r11-agent/0.2"
PROMPT_PATH = Path(__file__).resolve().parents[4] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"
ABSTAIN = "NOT_FOUND"
MAX_TOOL_RESULT_CHARS = 12_000
MAX_GAPS_SHOWN = 3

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

GAP_NOTE = {
    "en": "No summary is available for: {}.",
    "fr": "Aucun résumé n'est disponible pour : {}.",
    "ar": "لا يوجد ملخص متاح للفترات التالية: {}.",
}


class AgentStep(StrEnum):
    """Progress that can be shown to the user. Draft text is never reported."""

    WRITING = "writing"
    LOOKING_CLOSER = "looking_closer"
    CORRECTING = "correcting"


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
    plan: QueryPlan
    plan_count: int | None = None
    cameras: Mapping[UUID, str] = field(default_factory=dict)
    zone: tzinfo | None = None
    counts: list[CountFact] = field(default_factory=list)
    notes: dict[str, list[str]] = field(default_factory=dict)  # inspection results by clip id
    progress: Callable[[AgentStep], None] = lambda step: None
    fallback: str | None = None  # supported part of a rejected text
    evidence: dict[tuple, Citation] = field(default_factory=dict)
    trace: list[ToolTrace] = field(default_factory=list)
    searched: bool = False  # something was really looked up, so abstaining is meaningful
    model: str | None = None

    def add(self, items: Sequence[EvidenceItem]) -> list[Citation]:
        """Number new clips; a clip seen again keeps its id and gains later verification."""
        added: dict[str, Citation] = {}
        for item in items:
            key = evidence_key(item)
            known = self.evidence.get(key)
            if known is None:
                known = Citation.model_validate(
                    item.model_dump() | {"id": f"c{len(self.evidence) + 1}"}
                )
            else:
                changes = {
                    "found_by": list(dict.fromkeys([*known.found_by, *item.found_by])),
                    "caption": known.caption or item.caption,
                    "candidate_id": known.candidate_id or item.candidate_id,
                }
                if item.verified is not None:
                    changes["verified"] = item.verified
                known = known.model_copy(update=changes)
            self.evidence[key] = known
            added[known.id] = known
        return list(added.values())

    def facts(self) -> Facts:
        return Facts(
            plan=self.plan,
            evidence={c.id: c for c in self.evidence.values()},
            counts=self.counts,
            plan_count=self.plan_count,
            notes=self.notes,
            cameras=self.cameras,
            zone=self.zone,
        )


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


class AnswerAgent:
    def __init__(
        self,
        llm: ChatLLM,
        *,
        limits: AgentLimits | None = None,
        calibration: Calibration | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.llm = llm
        self.limits = limits or AgentLimits()
        self.calibration = calibration
        self.clock = clock

    def answer(
        self,
        query_id: UUID,
        plan: QueryPlan,
        tools: Sequence[Tool] = (),
        ranked: RankedResults | None = None,
        captions: Mapping[UUID, str] | None = None,
        *,
        overview: Overview | None = None,
        cameras: Mapping[UUID, str] | None = None,
        timezone: str | None = None,
        progress: Callable[[AgentStep], None] = lambda step: None,
    ) -> Answer:
        """Answer from `ranked` (R05) and any extra evidence the model fetches with `tools`.

        `captions` maps candidate ids to text; `Toolkit.seed` supplies it.
        `overview` is `Toolkit.overview()`, for long periods. `cameras` maps ids to names.
        `timezone` is the clock shown to the user when the plan has no period.

        With no tools this is the specification's single-call baseline.
        """
        by_name = {tool.name: tool for tool in tools}
        if len(by_name) != len(tools):
            raise ValueError("Tool names must be unique.")
        started = self.clock()
        zone = plan.time_range.timezone if plan.time_range else timezone
        run = _Run(
            deadline=started + self.limits.deadline_seconds,
            plan=plan,
            cameras=cameras or {},
            progress=progress,
            zone=ZoneInfo(zone) if zone else None,
        )
        if overview is not None and overview.items:
            run.searched = True
            run.add(overview.items)
        if ranked is not None:
            if ranked.query_id != query_id or ranked.plan != plan:
                raise ValueError("Ranked results must belong to this query and plan.")
            run.searched = True
            found = run.add(evidence_from_ranked(ranked, captions))
            if ranked.count is not None:
                run.plan_count = ranked.count
                run.counts.append(CountFact(ranked.count, frozenset(c.id for c in found)))

        failure = None
        try:
            if run.plan_count == 0:  # SQL already answered; a model could only add doubt
                status, text = AnswerStatus.NOT_FOUND, ""
            else:
                status, text = self._loop(plan, by_name, ranked, run)
        except _Failure as error:
            if run.fallback is not None:
                status, text = AnswerStatus.ANSWERED, run.fallback
            else:
                failure = error.code
                status = AnswerStatus.EVIDENCE_ONLY if run.evidence else AnswerStatus.FAILED

        evidence = list(run.evidence.values())
        confidence = None
        if status == AnswerStatus.ANSWERED:
            confidence = self._confidence(plan, text, evidence)
            if confidence is not None and confidence < self.calibration.abstain_below:
                status, confidence = AnswerStatus.NOT_FOUND, None
        stated = text if status == AnswerStatus.ANSWERED else ""
        count = _answer_count(plan, status, stated, run)
        if (
            count is None
            and status == AnswerStatus.ANSWERED
            and plan.aggregation == Aggregation.COUNT
        ):
            status, confidence = AnswerStatus.NOT_FOUND, None  # a count with no SQL behind it
        if status != AnswerStatus.ANSWERED:
            text = MESSAGES[status][plan.language]
        elif overview is not None and overview.gaps:
            text += "\n" + _gap_note(plan, overview.gaps, run.zone)
        cited = set(CITATION_MARKER.findall(text))
        return Answer(
            producer_version=PRODUCER_VERSION,
            query_id=query_id,
            plan=plan,
            status=status,
            text=text,
            citations=[c for c in evidence if c.id in cited],
            other_evidence=[c for c in evidence if c.id not in cited],
            confidence=confidence,
            count=count,
            failure=failure,
            tool_calls=run.trace,
            model=run.model,
            prompt_version=PROMPT_VERSION,
            latency_ms=self._elapsed_ms(started),
        )

    def _confidence(self, plan: QueryPlan, text: str, evidence: Sequence[Citation]) -> float | None:
        # Counts come from SQL: retrieval scores say nothing about them.
        if self.calibration is None or plan.question_type == QuestionType.COUNTING:
            return None
        ids = set(CITATION_MARKER.findall(text))
        signals = Signals.of([c for c in evidence if c.id in ids])
        return None if signals is None else self.calibration.confidence(signals)

    def _loop(
        self, plan: QueryPlan, tools: dict[str, Tool], ranked: RankedResults | None, run: _Run
    ) -> tuple[AnswerStatus, str]:
        messages = [
            ChatMessage("system", system_prompt()),
            ChatMessage("user", _question_message(plan, ranked, run)),
        ]
        specs = [
            ToolSpec(tool.name, tool.description, tool.arguments.model_json_schema())
            for tool in tools.values()
        ]
        corrections = 0
        run.progress(AgentStep.WRITING)
        while True:
            # Every requested call is traced, even a refused one, so the loop terminates.
            can_call = bool(specs) and len(run.trace) < self.limits.max_tool_calls
            reply = self._ask(messages, specs if can_call else None, run)
            if reply.tool_calls and can_call:
                run.progress(AgentStep.LOOKING_CLOSER)
                messages.append(ChatMessage("assistant", reply.text, reply.tool_calls))
                for call in reply.tool_calls:
                    content = self._call_tool(call, tools, run)
                    messages.append(ChatMessage("tool", content, tool_call_id=call.call_id))
                run.progress(AgentStep.WRITING)
                continue

            text = tidy(reply.text)
            if _abstains(text):
                problems = _abstention_problems(run)
                if not problems:
                    return AnswerStatus.NOT_FOUND, ""
            else:
                checked = review(text, run.facts())
                if not checked.problems:
                    return AnswerStatus.ANSWERED, text
                problems = checked.problems
                run.fallback = checked.supported or run.fallback
            if corrections >= self.limits.max_corrections:
                raise _Failure(AnswerFailure.INVALID_ANSWER)
            corrections += 1
            run.progress(AgentStep.CORRECTING)
            messages.append(ChatMessage("assistant", reply.text))
            messages.append(ChatMessage("user", _correction(problems)))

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
            outcome, error, result = self._execute(call, tools, run, remaining)
            if result is not None:
                run.searched = True
                citations = run.add(result.evidence)
                if result.count is not None:
                    run.counts.append(CountFact(result.count, frozenset(c.id for c in citations)))
                if observation := result.content.get("observation"):
                    for citation in citations:
                        run.notes.setdefault(citation.id, []).append(str(observation))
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
        return _tool_message(result, citations, run)

    @staticmethod
    def _execute(
        call: ToolCall, tools: dict[str, Tool], run: _Run, remaining: float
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
            known = {c.id: c for c in run.evidence.values()}
            return ToolOutcome.OK, "", tool.run(arguments, evidence=known, timeout=remaining)
        except ToolError as error:
            return ToolOutcome.FAILED, str(error), None
        except Exception:
            # One broken tool must not lose the evidence already found by the others.
            logger.exception("Tool %s failed unexpectedly", call.name)
            return ToolOutcome.FAILED, "The tool failed.", None

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self.clock() - started) * 1000))


def _evidence_view(citation: Citation, run: _Run) -> dict:
    def local(moment: datetime) -> str:
        # The database returns UTC; people and captions use the camera's clock.
        return (moment.astimezone(run.zone) if run.zone else moment).isoformat(timespec="seconds")

    view = {
        "id": citation.id,
        "camera": run.cameras.get(citation.clip.camera_id),
        "camera_id": str(citation.clip.camera_id),
        "video_id": str(citation.video_id),
        "t_start_abs": local(citation.t_start_abs),
        "t_end_abs": local(citation.t_end_abs),
        "score": None if citation.score is None else round(citation.score, 4),
        "caption": citation.caption,
        "verified": citation.verified,
    }
    return {key: value for key, value in view.items() if value is not None}


def _question_message(plan: QueryPlan, ranked: RankedResults | None, run: _Run) -> str:
    message: dict = {
        "question": plan.question,
        "language": plan.language,
        "plan": plan.model_dump(
            mode="json",
            exclude_none=True,
            exclude={"question", "language", "schema_version", "producer_version"},
        ),
        "evidence": [_evidence_view(c, run) for c in run.evidence.values()],
    }
    if ranked is not None and ranked.count is not None:
        message["sql_count"] = ranked.count
    return json.dumps(message, ensure_ascii=False)


def _answer_count(plan: QueryPlan, status: AnswerStatus, text: str, run: _Run) -> int | None:
    """SQL count reported with a counting answer: the plan count, else the one the text states."""
    if plan.aggregation != Aggregation.COUNT:
        return None
    if status == AnswerStatus.NOT_FOUND:
        return 0 if run.plan_count == 0 else None
    if run.plan_count is not None or status != AnswerStatus.ANSWERED:
        return run.plan_count
    if not run.counts:
        return None
    stated = {
        int(n) for n in re.findall(r"(?<![\d.:])\d+(?![\d.:])", CITATION_MARKER.sub(" ", text))
    }
    return next((c.value for c in reversed(run.counts) if c.value in stated), run.counts[-1].value)


def _tool_message(result: ToolResult, citations: list[Citation], run: _Run) -> str:
    message: dict = {"evidence": [_evidence_view(c, run) for c in citations]}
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


def _abstains(text: str) -> bool:
    return text.strip(" .`\"'*") == ABSTAIN


def _abstention_problems(run: _Run) -> list[str]:
    if not run.searched:
        return [f"No search has succeeded yet, so {ABSTAIN} is not justified. Search first."]
    if run.plan_count:
        return [f"The event count is {run.plan_count}. State it and cite the clips."]
    return []


def _correction(problems: list[str]) -> str:
    return (
        "Your answer cannot be shown:\n- "
        + "\n- ".join(problems[:8])
        + f"\nWrite the whole answer again, or reply {ABSTAIN}."
    )


def _gap_note(
    plan: QueryPlan, gaps: Sequence[tuple[datetime, datetime]], zone: tzinfo | None
) -> str:
    """Written by code, so the reader knows which part of the period was not summarized."""
    period = plan.time_range
    days = (period.t_end_abs - period.t_start_abs).total_seconds() > 86_400
    form = "%d/%m %H:%M" if days else "%H:%M"
    shown = [
        " – ".join(moment.astimezone(zone).strftime(form) for moment in gap)
        for gap in gaps[:MAX_GAPS_SHOWN]
    ]
    if len(gaps) > MAX_GAPS_SHOWN:
        shown.append("…")
    return GAP_NOTE[plan.language].format(", ".join(shown))
