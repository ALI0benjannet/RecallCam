"""R08 answering agent on the OpenAI Agents SDK: plan and evidence -> normalized Answer.

The SDK runs the model and the R09 tools (`Runner.run_streamed`). This module decides what
runs, numbers the evidence, enforces the limits, streams only checked text and turns every
failure into an explicit status. R11 checks each streamed segment and the whole answer
(`faithfulness`) and scores the cited evidence (`calibration`).
See docs/Agent_Runtime_and_Streaming.md.
"""

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, Self
from uuid import UUID
from zoneinfo import ZoneInfo

import openai
from agents import Agent, FunctionTool, ModelSettings, RunConfig, Runner, set_tracing_disabled
from agents.exceptions import AgentsException, MaxTurnsExceeded
from agents.models.interface import Model
from agents.tool_context import ToolContext
from pydantic import ValidationError

from recallcam_backend.query.calibration import Calibration, Signals
from recallcam_backend.query.faithfulness import (
    CountFact,
    Facts,
    review,
    segment_ok,
    stated_numbers,
    tidy,
    whole_name,
)
from recallcam_backend.query.planner.time_resolution import normalize
from recallcam_backend.query.retrieval.ports import NamedArea
from recallcam_backend.query.tools.base import (
    Overview,
    Scene,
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
from recallcam_shared.contracts.stream import ToolState, tool_key
from recallcam_shared.inference.llm import LLMError, LLMErrorCode, ToolCall
from recallcam_shared.settings import Settings

logger = logging.getLogger(__name__)

PROMPT_VERSION = "answer_agent.v0.7"
PRODUCER_VERSION = "r08-sdk-agent/0.6"
PROMPT_PATH = Path(__file__).resolve().parents[4] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"
ABSTAIN = "NOT_FOUND"
MAX_RECHECK_IDS = 8  # captioned clips named in the single reminder before abstaining
MAX_TOOL_RESULT_CHARS = 20_000  # sixteen tracks with their captions
MAX_GAPS_SHOWN = 3
EXTRA_TURNS = 2  # model turns beyond one per allowed tool call: the answer and a spare

# Questions, captions and tool results must never leave for a trace service.
set_tracing_disabled(True)
RUN_CONFIG = RunConfig(
    tracing_disabled=True,
    trace_include_sensitive_data=False,
    workflow_name="recallcam-answer",
    tool_not_found_behavior="return_error_to_model",
)
# A sentence end, the citation markers after it, then a space: a segment can be checked.
_SEGMENT_END = re.compile(r"(?:[.!?؟。](?:\s*\[c\d+\])*\s+|\n+)(?=[^\s\[]|$)")
# In a `normalize`d question: "came in, then left", "entrées puis sorties", "دخل ثم خرج".
_IN_ORDER = re.compile(
    r"\b(?:then|after|afterwards?|before|followed by|puis|ensuite|apres|avant|suivie?s?)\b"
    r"|(?<!\w)[وف]?(?:ثم|بعد|قبل)(?!\w)"
)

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

NO_INDEX = {
    "en": "I don't have indexed recording data for the requested cameras yet, so I can't "
    "answer this question from footage. This does not mean that nothing happened.",
    "fr": "Je ne dispose pas encore d'enregistrements indexés pour les caméras demandées. "
    "Je ne peux donc pas répondre à partir des images. Cela ne signifie pas qu'il ne "
    "s'est rien passé.",
    "ar": "لا تتوفر لديّ تسجيلات مفهرسة للكاميرات المطلوبة بعد، لذلك لا أستطيع الإجابة "
    "من الفيديو. هذا لا يعني أنه لم يحدث شيء.",
}

GAP_NOTE = {
    "en": "No summary is available for: {}.",
    "fr": "Aucun résumé n'est disponible pour : {}.",
    "ar": "لا يوجد ملخص متاح للفترات التالية: {}.",
}


class AgentStep(StrEnum):
    """Progress that can be shown to the user. Unchecked text is never reported."""

    WRITING = "writing"
    LOOKING_CLOSER = "looking_closer"
    CORRECTING = "correcting"


EventSink = Callable[[str, dict[str, Any]], None]  # (event type, fields) for the chat stream


class Cancelled(Exception):
    """The question was stopped. `trace` holds the tool calls that ran before."""

    def __init__(self, trace: list[ToolTrace]) -> None:
        super().__init__("cancelled")
        self.trace = trace


@dataclass(frozen=True)
class AgentLimits:
    max_tool_calls: int = 6
    deadline_seconds: float = 60.0
    max_corrections: int = 1  # extra turns granted to fix an invalid final answer
    answer_share: float = 0.25  # last part of the deadline, kept from tools to write the answer

    def __post_init__(self) -> None:
        if self.max_tool_calls < 0 or self.max_corrections < 0 or self.deadline_seconds <= 0:
            raise ValueError("Agent limits must be non-negative, with a positive deadline.")
        if not 0 <= self.answer_share < 1:
            raise ValueError("The answer's share of the deadline must be in [0, 1).")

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
    tools_until: float  # tools stop here: the rest of the time is for the answer
    plan: QueryPlan
    plan_count: int | None = None
    cameras: Mapping[UUID, str] = field(default_factory=dict)
    zone: tzinfo | None = None
    counts: list[CountFact] = field(default_factory=list)
    notes: dict[str, list[str]] = field(default_factory=dict)  # inspection results by clip id
    records: dict[str, list[str]] = field(default_factory=dict)  # tracking facts by clip id
    areas: Sequence[NamedArea] = ()
    listed: set[str] | None = None  # tracks given with the question; None if there is no list
    context: set[str] = field(default_factory=set)  # those that no search returned
    progress: Callable[[AgentStep], None] = lambda step: None
    fallback: str | None = None  # supported part of a rejected text
    evidence: dict[tuple, Citation] = field(default_factory=dict)
    trace: list[ToolTrace] = field(default_factory=list)
    out_of_time: bool = False  # `tools_until` passed; only a tool call sets it, see `enabled`
    searched: bool = False  # something was really looked up, so abstaining is meaningful
    no_index: bool = False  # an authorized tool confirmed absent published data, not zero events
    described: list[str] = field(default_factory=list)  # clips a tool returned with a caption
    rechecked: bool = False  # the model was already asked to reread them before abstaining
    model: str | None = None
    emit: EventSink = lambda kind, fields: None
    cancel: threading.Event | None = None
    abort: "_Failure | None" = None  # raised by a tool, ends the SDK run
    stop: Callable[[], None] = lambda: None  # cancels the current SDK run
    segments: "_Segments | None" = None

    _lock: asyncio.Lock | None = None

    def cancelled(self) -> bool:
        return self.cancel is not None and self.cancel.is_set()

    @property
    def lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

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

    def read(self, result: ToolResult) -> list[Citation]:
        """Number the clips of a result and keep what tracking measured on each one."""
        citations = self.add(result.evidence)
        for item, facts in zip(result.evidence, result.records, strict=bool(result.records)):
            known = self.records.setdefault(self.evidence[evidence_key(item)].id, [])
            known += [fact for fact in facts if fact not in known]
        return citations

    def facts(self) -> Facts:
        return Facts(
            plan=self.plan,
            evidence={c.id: c for c in self.evidence.values()},
            counts=self.counts,
            plan_count=self.plan_count,
            notes={
                cid: [*self.notes.get(cid, ()), *self.records.get(cid, ())]
                for cid in {*self.notes, *self.records}
            },
            cameras=self.cameras,
            areas=[area.name for area in self.areas],
            zone=self.zone,
        )


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


class AnswerAgent:
    """One SDK agent run per question; no session or conversation is kept between them."""

    def __init__(
        self,
        model: Model,
        *,
        limits: AgentLimits | None = None,
        calibration: Calibration | None = None,
        clock: Callable[[], float] = time.monotonic,
        model_settings: ModelSettings | None = None,
    ) -> None:
        self.model = model
        self.limits = limits or AgentLimits()
        self.calibration = calibration
        self.clock = clock
        # One tool at a time: tools share the deadline and the numbered evidence.
        self.model_settings = model_settings or ModelSettings(
            temperature=0, parallel_tool_calls=False
        )

    def answer(
        self,
        query_id: UUID,
        plan: QueryPlan,
        tools: Sequence[Tool] = (),
        ranked: RankedResults | None = None,
        captions: Mapping[UUID, str] | None = None,
        *,
        overview: Overview | None = None,
        scene: Scene | None = None,
        cameras: Mapping[UUID, str] | None = None,
        timezone: str | None = None,
        progress: Callable[[AgentStep], None] = lambda step: None,
        events: EventSink = lambda kind, fields: None,
        cancel: threading.Event | None = None,
    ) -> Answer:
        """Answer from `ranked` (R05) and any extra evidence the model fetches with `tools`.

        `captions` maps candidate ids to text; `Toolkit.seed` supplies it.
        `overview` is `Toolkit.overview()`, for long periods. `scene` is `Toolkit.scene()`:
        named areas and the tracks of a short period. `cameras` maps ids to names.
        `timezone` is the clock shown to the user when the plan has no period.

        With no tools this is the specification's single-call baseline.
        `events` receives tool cards and checked text while the answer is written.
        Setting `cancel` stops the run: no tool or model call starts afterwards and
        `Cancelled` is raised. Runs its own event loop: call it from a worker thread.
        """
        return asyncio.run(
            self._answer(
                query_id,
                plan,
                tools,
                ranked,
                captions,
                overview=overview,
                scene=scene,
                cameras=cameras,
                timezone=timezone,
                progress=progress,
                events=events,
                cancel=cancel,
            )
        )

    async def _answer(
        self,
        query_id: UUID,
        plan: QueryPlan,
        tools: Sequence[Tool],
        ranked: RankedResults | None,
        captions: Mapping[UUID, str] | None,
        *,
        overview: Overview | None,
        scene: Scene | None,
        cameras: Mapping[UUID, str] | None,
        timezone: str | None,
        progress: Callable[[AgentStep], None],
        events: EventSink,
        cancel: threading.Event | None,
    ) -> Answer:
        by_name = {tool.name: tool for tool in tools}
        if len(by_name) != len(tools):
            raise ValueError("Tool names must be unique.")
        started = self.clock()
        zone = plan.time_range.timezone if plan.time_range else timezone
        run = _Run(
            deadline=started + self.limits.deadline_seconds,
            tools_until=started + self.limits.deadline_seconds * (1 - self.limits.answer_share),
            plan=plan,
            cameras=cameras or {},
            progress=progress,
            zone=ZoneInfo(zone) if zone else None,
            emit=events,
            cancel=cancel,
        )
        run.segments = _Segments(run)
        if run.cancelled():
            raise Cancelled(run.trace)
        if overview is not None and overview.items:
            run.searched = True
            run.add(overview.items)
        found = []
        if ranked is not None:
            if ranked.query_id != query_id or ranked.plan != plan:
                raise ValueError("Ranked results must belong to this query and plan.")
            run.searched = True
            found = run.add(evidence_from_ranked(ranked, captions))
        if scene is not None:
            run.areas = scene.areas
            if scene.tracks is not None:
                before = {c.id for c in run.evidence.values()}
                run.listed = {c.id for c in run.read(scene.tracks)}
                run.context = run.listed - before
                run.searched = run.searched or bool(run.listed)
        if ranked is not None and _counts_the_question(ranked.count, run):
            run.plan_count = ranked.count
            run.counts.append(CountFact(ranked.count, frozenset(c.id for c in found)))

        failure = None
        try:
            if run.plan_count == 0:  # SQL already answered; a model could only add doubt
                status, text = AnswerStatus.NOT_FOUND, ""
            else:
                status, text = await self._loop(plan, by_name, run)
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
            text = (
                NO_INDEX if run.no_index and status == AnswerStatus.NOT_FOUND else MESSAGES[status]
            )[plan.language]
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
            other_evidence=[c for c in evidence if c.id not in cited | run.context],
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

    async def _loop(
        self, plan: QueryPlan, tools: dict[str, Tool], run: _Run
    ) -> tuple[AnswerStatus, str]:
        agent = Agent(
            name="recallcam-answer",
            instructions=system_prompt(),
            model=self.model,
            model_settings=self.model_settings,
            tools=[self._sdk_tool(tool, tools, run) for tool in tools.values()],
        )
        items: list = [{"role": "user", "content": _question_message(plan, run)}]
        corrections = 0
        run.progress(AgentStep.WRITING)
        while True:
            result = await self._stream(agent, items, tools, run)
            text = tidy(str(result.final_output or ""))
            if _abstains(text):
                problems = _abstention_problems(run)
                if not problems:
                    reminder = _recheck(run)
                    if not reminder:
                        return AnswerStatus.NOT_FOUND, ""
                    # One extra turn of its own: the correction budget stays for the answer.
                    items = [*result.to_input_list(), {"role": "user", "content": reminder}]
                    continue
            else:
                checked = review(text, run.facts())
                if not checked.problems:
                    return AnswerStatus.ANSWERED, text
                problems = checked.problems
                run.fallback = checked.supported or run.fallback
            if corrections >= self.limits.max_corrections:
                raise _Failure(AnswerFailure.INVALID_ANSWER)
            corrections += 1
            run.segments.reset()  # the corrected answer replaces what was shown
            run.progress(AgentStep.CORRECTING)
            items = [
                *result.to_input_list(),
                {"role": "user", "content": _correction(problems)},
            ]

    async def _stream(self, agent: Agent, items: list, tools: dict[str, Tool], run: _Run):
        """One SDK run until the model answers in text, with the deadline and cancellation."""
        remaining = run.deadline - self.clock()
        if remaining <= 0:
            raise _Failure(AnswerFailure.DEADLINE_EXCEEDED)
        result = Runner.run_streamed(
            agent,
            input=items,
            max_turns=self.limits.max_tool_calls + EXTRA_TURNS,
            run_config=RUN_CONFIG,
        )
        run.stop = result.cancel
        watcher = asyncio.create_task(_watch(run))
        try:
            async with asyncio.timeout(remaining):
                async for event in result.stream_events():
                    self._on_event(event, tools, run)
        except TimeoutError as error:
            result.cancel()
            raise _Failure(AnswerFailure.DEADLINE_EXCEEDED) from error
        except MaxTurnsExceeded as error:
            raise _Failure(AnswerFailure.INVALID_ANSWER) from error
        except (LLMError, openai.OpenAIError, AgentsException) as error:
            code = self._failure_of(error, run)
            logger.warning("Model call failed: %s (%s)", type(error).__name__, code.value)
            raise _Failure(code) from error
        finally:
            watcher.cancel()
            run.stop = lambda: None
        if run.cancelled():
            raise Cancelled(run.trace)
        if run.abort is not None:
            raise run.abort
        return result

    def _on_event(self, event: Any, tools: dict[str, Tool], run: _Run) -> None:
        if event.type == "raw_response_event":
            run.model = run.model or _model_name(self.model)
            if event.data.type == "response.output_text.delta":
                run.segments.feed(event.data.delta)
            elif event.data.type == "response.completed" and not any(
                getattr(item, "type", "") == "function_call" for item in event.data.response.output
            ):
                run.segments.flush()  # the last sentence has no space after it
        elif event.type == "run_item_stream_event" and event.name == "tool_called":
            run.segments.discard()  # text written before a tool call is not the answer
            name = getattr(event.item.raw_item, "name", "")
            if name not in tools:  # the SDK answers the model itself; keep it in the audit
                run.trace.append(
                    ToolTrace(
                        name=name.strip() or "unnamed",
                        arguments=str(getattr(event.item.raw_item, "arguments", "")),
                        outcome=ToolOutcome.UNKNOWN_TOOL,
                        latency_ms=0,
                    )
                )

    def _failure_of(self, error: Exception, run: _Run) -> AnswerFailure:
        if self.clock() >= run.deadline:
            return AnswerFailure.DEADLINE_EXCEEDED
        if isinstance(error, LLMError):
            unavailable = error.code in (
                LLMErrorCode.UNAVAILABLE,
                LLMErrorCode.TIMEOUT,
                LLMErrorCode.RATE_LIMITED,
            )
        elif isinstance(error, openai.APIStatusError):
            unavailable = error.status_code in (408, 429) or error.status_code >= 500
        else:
            unavailable = isinstance(error, openai.APIConnectionError)  # includes timeouts
        return AnswerFailure.LLM_UNAVAILABLE if unavailable else AnswerFailure.LLM_ERROR

    def _sdk_tool(self, tool: Tool, tools: dict[str, Tool], run: _Run) -> FunctionTool:
        """An R09 tool for the SDK. The model only chooses arguments; the scope stays bound."""

        async def invoke(context: ToolContext, arguments: str) -> str:
            call = ToolCall(context.tool_call_id, tool.name, arguments)
            card = context.tool_call_id or f"t{len(run.trace) + 1}"
            async with run.lock:
                if run.cancelled() or run.abort is not None:
                    return json.dumps({"error": "The question was stopped."})
                run.progress(AgentStep.LOOKING_CLOSER)
                run.emit(
                    "tool",
                    {
                        "call_id": card,
                        "tool": tool_key(tool.name).value,
                        "state": ToolState.RUNNING.value,
                    },
                )
                try:
                    content, state, found = await asyncio.to_thread(
                        self._call_tool, call, tools, run
                    )
                except _Failure as failure:
                    run.abort = failure
                    run.stop()
                    content, state, found = (
                        json.dumps({"error": "Time is up."}),
                        ToolState.FAILED,
                        None,
                    )
                if run.cancelled():
                    state = ToolState.CANCELLED
                    run.stop()  # before the SDK asks the model again
                elif run.abort is None and self.clock() >= run.deadline:
                    run.abort = _Failure(AnswerFailure.DEADLINE_EXCEEDED)  # no model call after
                    run.stop()
                run.emit(
                    "tool",
                    {
                        "call_id": card,
                        "tool": tool_key(tool.name).value,
                        "state": state.value,
                        "found": found,
                    },
                )
                run.progress(AgentStep.WRITING)
                return content

        def enabled(*_: object) -> bool:
            # Tools are withdrawn once the budget is spent, so the model has to answer. The SDK
            # asks again before running a call and fails the whole run if the reply changed
            # since the model's turn began: never read the clock here.
            return (
                len(run.trace) < self.limits.max_tool_calls
                and not run.out_of_time
                and not run.cancelled()
            )

        return FunctionTool(
            name=tool.name,
            description=tool.description,
            params_json_schema=tool.arguments.model_json_schema(),
            on_invoke_tool=invoke,
            strict_json_schema=False,
            is_enabled=enabled,
        )

    def _call_tool(
        self, call: ToolCall, tools: dict[str, Tool], run: _Run
    ) -> tuple[str, ToolState, int | None]:
        """Run one call in a worker thread: the content for the model and the card state."""
        started = self.clock()
        result, citations = None, []
        if len(run.trace) >= self.limits.max_tool_calls:
            outcome, error = ToolOutcome.BUDGET_EXHAUSTED, "Tool budget exhausted. Answer now."
        elif started >= run.deadline:
            raise _Failure(AnswerFailure.DEADLINE_EXCEEDED)
        elif (remaining := run.tools_until - started) <= 0:
            outcome, error = ToolOutcome.BUDGET_EXHAUSTED, "No time left for tools. Answer now."
        else:
            outcome, error, result = self._execute(call, tools, run, remaining)
            if result is not None:
                run.no_index = result.content.get("availability") == "no_index"
                if run.no_index:
                    outcome = ToolOutcome.FAILED
                else:
                    run.searched = True
                citations = run.read(result)
                run.context -= {c.id for c in citations}
                run.described += [
                    c.id
                    for c in citations
                    if c.caption and c.verified is not False and c.id not in run.described
                ]
                if result.count is not None:
                    shown = frozenset(c.id for c in citations)
                    run.counts.append(CountFact(result.count, shown, refined=result.refined))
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
        run.out_of_time = self.clock() >= run.tools_until
        if result is None:
            return json.dumps({"error": error}, ensure_ascii=False), ToolState.FAILED, None
        if result.content.get("availability") == "no_index":
            return _tool_message(result, citations, run), ToolState.FAILED, None
        return _tool_message(result, citations, run), ToolState.COMPLETED, len(citations)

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


class _Segments:
    """Checked answer text for the chat. A sentence is shown once R11 accepts it.

    A piece that fails waits for more text; it is never shown unchecked. `reset` withdraws
    everything shown, for a correction; the final answer always replaces the streamed text.
    """

    def __init__(self, run: _Run) -> None:
        self.run = run
        self.version = 1
        self.shown = ""
        self.pending = ""

    def feed(self, delta: str) -> None:
        self.pending += delta
        ends = list(_SEGMENT_END.finditer(self.pending))
        if not ends:
            return
        self._show(self.pending[: ends[-1].end()])

    def flush(self) -> None:
        """The model finished its message: check what is left, as one piece."""
        if self.pending.strip():
            self._show(self.pending)

    def _show(self, piece: str) -> None:
        if not segment_ok(tidy(piece), self.run.facts()):
            return
        self.pending = self.pending[len(piece) :]
        self.shown += piece
        self.run.emit(
            "text",
            {
                "version": self.version,
                "delta": piece,
                "citations": list(dict.fromkeys(CITATION_MARKER.findall(piece))),
            },
        )

    def discard(self) -> None:
        """The model went on to call a tool: what it wrote is not the answer."""
        self.reset()

    def reset(self) -> None:
        self.pending = ""
        if self.shown:
            self.shown = ""
            self.version += 1
            self.run.emit("reset", {"version": self.version})


async def _watch(run: _Run) -> None:
    """Stop the SDK run as soon as the question is cancelled."""
    while not run.cancelled():
        await asyncio.sleep(0.05)
    run.stop()


def _model_name(model: Model) -> str | None:
    name = getattr(model, "model", None)
    return name if isinstance(name, str) and name else None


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
        "tracking": "; ".join(run.records.get(citation.id, ())) or None,
        "caption": citation.caption,
        "verified": citation.verified,
    }
    return {key: value for key, value in view.items() if value is not None}


def _question_message(plan: QueryPlan, run: _Run) -> str:
    message: dict = {
        "question": plan.question,
        "language": plan.language,
        "plan": plan.model_dump(
            mode="json",
            exclude_none=True,
            exclude={"question", "language", "schema_version", "producer_version"},
        ),
    }
    if run.areas:
        message["areas"] = [
            {"camera": run.cameras.get(a.camera_id), a.kind: a.name} for a in run.areas
        ]
    listed = run.listed or set()
    if run.listed is not None:
        message["tracks"] = [
            {
                key: value
                for key, value in _evidence_view(c, run).items()
                if key not in ("camera_id", "video_id")
            }
            for c in sorted(run.evidence.values(), key=lambda c: c.t_start_abs)
            if c.id in listed
        ]
    message["evidence"] = [
        _evidence_view(c, run) for c in run.evidence.values() if c.id not in listed
    ]
    if run.plan_count is not None:
        message["sql_count"] = run.plan_count
    return json.dumps(message, ensure_ascii=False)


def _counts_the_question(count: int | None, run: _Run) -> bool:
    """Whether the SQL count of the planned events is the number the question asks for.

    Without an event type, one passage adds up an entry, an exit and zone events. SQL did not
    filter an action ("walks towards the camera"), nor a line or zone named in the question,
    nor an order: "came in, then left" is not the sum of entries and exits. The agent then has
    to count with a tool. Zero stays zero: no recorded event matched at all, unless a listed
    track may be the described person, with a colour that tracking could not read.
    """
    plan = run.plan
    if count is None:
        return False
    if count == 0:
        described = any(
            s.upper_colour or s.lower_colour or s.colour or s.carried for s in plan.subjects
        )
        return not (described and run.listed)
    question = normalize(plan.question)
    named = any(whole_name(area.name).search(question) for area in run.areas)
    if plan.time_range and plan.time_range.expression:  # "after 6 pm" orders no event
        question = question.replace(normalize(plan.time_range.expression), " ")
    ordered = len(plan.event_types) > 1 and _IN_ORDER.search(question)
    return bool(plan.event_types and not plan.actions and not named and not ordered)


def _answer_count(plan: QueryPlan, status: AnswerStatus, text: str, run: _Run) -> int | None:
    """SQL count reported with a counting answer: the one the text states."""
    if plan.aggregation != Aggregation.COUNT:
        return None
    if status == AnswerStatus.NOT_FOUND:
        return 0 if run.plan_count == 0 else None
    if status != AnswerStatus.ANSWERED:
        return run.plan_count
    counts = [c.value for c in run.counts if run.plan_count is None or c.refined]
    if run.plan_count is not None:
        counts.append(run.plan_count)
    if not counts:
        return None
    stated = stated_numbers(text)
    # "One person" is not read as a number, because "one" is mostly an article.
    return next((n for n in reversed(counts) if n in stated), 1 if 1 in counts else counts[-1])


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
    if not run.searched and not run.no_index:
        return [f"No search has succeeded yet, so {ABSTAIN} is not justified. Search first."]
    if run.plan_count and not any(count.refined for count in run.counts):
        return [f"The event count is {run.plan_count}. State it and cite the clips."]
    return []


def _recheck(run: _Run) -> str:
    """Once per question: a tool described clips, yet the model abstained.

    Measured on Gemini (22 Dec 2026): a clip first listed without a caption kept the model
    on NOT_FOUND after a tool returned the same id with a matching caption. One reminder
    to reread those captions; abstaining again is accepted.
    """
    if run.rechecked or not run.described:
        return ""
    run.rechecked = True
    ids = ", ".join(run.described[:MAX_RECHECK_IDS])
    return (
        f"Tool results gave captions for {ids}. Read them again: if one supports an "
        f"answer, answer and cite it; otherwise reply {ABSTAIN} again."
    )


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
