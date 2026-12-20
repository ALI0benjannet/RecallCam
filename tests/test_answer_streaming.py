"""R08/R11/R12 streamed answers on the OpenAI Agents SDK, with scripted models.

Synthetic data only: these tests establish when text may be shown, tool cards and
cancellation, not answer quality or a real server's streaming support.
"""

import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_model import chat_model
from pydantic import SecretStr
from test_agent_tools import CALLER
from test_answer_agent import CLIP, PLAN, QUERY_ID, RANKED, FakeLLM, FixtureSearch, search

from recallcam_backend.query.agent import RUN_CONFIG, AgentLimits, AnswerAgent, Cancelled
from recallcam_backend.query.answer_model import AnswerModelUnavailable, answer_model
from recallcam_backend.query.investigation import InvestigationRequest
from recallcam_backend.query.tools import ToolError, ToolResult
from recallcam_shared.contracts.answer import AnswerStatus, ToolOutcome
from recallcam_shared.contracts.stream import STREAM_EVENT
from recallcam_shared.inference.llm import LLMReply, ToolCall
from recallcam_shared.settings import Settings

FIRST = "Une personne entre à 10:00:00 [c1]. "
SECOND = "Elle porte un sac à dos rouge [c1]."
WRONG = "Il y avait 5 personnes [c1]."


class Recorder:
    """Collects stream events as the route would send them, and checks their shape."""

    def __init__(self):
        self.events = []
        self.first_text = threading.Event()

    def __call__(self, kind, fields):
        event = {"type": kind, **fields}
        STREAM_EVENT.validate_python(event | {"query_id": str(QUERY_ID), "seq": len(self.events)})
        self.events.append(event)
        if kind == "text":
            self.first_text.set()

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]

    def text(self, version=None):
        return "".join(
            e["delta"] for e in self.of("text") if version is None or e["version"] == version
        )


def run(model, tools=(), ranked=RANKED, **options):
    recorder = Recorder()
    agent = AnswerAgent(model, limits=AgentLimits(), clock=lambda: 0.0)
    answer = agent.answer(QUERY_ID, PLAN, tools, ranked, events=recorder, **options)
    return answer, recorder


def test_first_checked_sentence_is_sent_before_the_model_finishes():
    gate = threading.Event()
    model = chat_model(FakeLLM(FIRST + SECOND), gate=gate, hold_after=6)  # holds "Elle"
    recorder, result = Recorder(), {}
    agent = AnswerAgent(model, limits=AgentLimits(), clock=lambda: 0.0)

    def work():
        result["answer"] = agent.answer(QUERY_ID, PLAN, (), RANKED, events=recorder)

    thread = threading.Thread(target=work)
    thread.start()
    try:
        assert recorder.first_text.wait(5), "no checked text while the model was still writing"
        assert "answer" not in result  # the model has not finished its reply
        assert recorder.text() == FIRST
    finally:
        gate.set()
        thread.join(10)
    assert result["answer"].status == AnswerStatus.ANSWERED
    assert result["answer"].text == FIRST + SECOND


def test_unsupported_sentence_is_never_shown_and_the_correction_replaces_the_text():
    answer, recorder = run(chat_model(FakeLLM(FIRST + WRONG + " Fin.", FIRST + SECOND)))
    assert all("5" not in e["delta"] for e in recorder.of("text"))
    assert recorder.text(version=1) == FIRST  # checked, then withdrawn by the correction
    assert recorder.of("reset") == [{"type": "reset", "version": 2}]
    assert recorder.text(version=2) == FIRST + SECOND  # the last sentence too, once complete
    assert answer.status == AnswerStatus.ANSWERED and answer.text == FIRST + SECOND


class Writer:
    """First turn writes a sentence, then calls a tool; second turn answers."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, *, tools=None, timeout=None):
        self.calls += 1
        if self.calls == 1:
            call = ToolCall("c", "search_chunks", '{"text": "x"}')
            return LLMReply(FIRST + "Je vérifie.", "fake", (call,))
        return LLMReply(FIRST + SECOND, "fake")


def test_text_written_before_a_tool_call_is_withdrawn():
    answer, recorder = run(chat_model(Writer()), [FixtureSearch()])
    kinds = [e["type"] for e in recorder.events]
    assert kinds.index("reset") < kinds.index("tool")
    assert recorder.text(version=2) == FIRST + SECOND
    assert answer.status == AnswerStatus.ANSWERED


def test_tool_cards_follow_each_call_without_its_arguments():
    empty = FixtureSearch(ToolResult(evidence=()))
    broken = FixtureSearch(ToolError("index down"))
    llm = FakeLLM([search("secret words")], [search("again")], FIRST + SECOND)
    tools = iter([empty, broken])

    class Switch(FixtureSearch):  # one tool name, two behaviours in turn
        def run(self, arguments, *, evidence, timeout):
            return next(tools).run(arguments, evidence=evidence, timeout=timeout)

    answer, recorder = run(chat_model(llm), [Switch()])
    cards = recorder.of("tool")
    assert [(c["tool"], c["state"], c.get("found")) for c in cards] == [
        ("search", "running", None),
        ("search", "completed", 0),  # finished, found nothing
        ("search", "running", None),
        ("search", "failed", None),
    ]
    assert cards[0]["call_id"] == cards[1]["call_id"] != cards[2]["call_id"]
    sent = json.dumps(recorder.events, ensure_ascii=False)
    assert "secret words" not in sent and "index down" not in sent
    assert [t.outcome for t in answer.tool_calls] == [ToolOutcome.OK, ToolOutcome.FAILED]


def test_stop_prevents_any_later_tool_or_model_call():
    cancel = threading.Event()
    tool = FixtureSearch(on_run=cancel.set)  # the user presses Stop while the tool runs
    llm = FakeLLM([search()], [search("more")], FIRST + SECOND)
    model = chat_model(llm)
    with pytest.raises(Cancelled) as stopped:
        run(model, [tool], cancel=cancel)
    assert len(tool.calls) == 1 and model.calls == 1
    assert [t.outcome for t in stopped.value.trace] == [ToolOutcome.OK]


def test_a_stopped_question_never_starts():
    cancel = threading.Event()
    cancel.set()
    model = chat_model(FakeLLM(FIRST))
    with pytest.raises(Cancelled):
        run(model, cancel=cancel)
    assert model.calls == 0


def test_streamed_citations_name_known_clips():
    answer, recorder = run(chat_model(FakeLLM(FIRST + SECOND)))
    for event in recorder.of("text"):
        assert set(event["citations"]) <= {c.id for c in answer.citations}
    assert answer.citations[0].clip == CLIP.clip


def test_traces_never_leave_and_the_server_is_explicit():
    assert RUN_CONFIG.tracing_disabled and not RUN_CONFIG.trace_include_sensitive_data
    settings = Settings(
        _env_file=None,
        llm_base_url="http://127.0.0.1:1234/v1/",
        llm_model_id="local-model",
        llm_api_key=SecretStr(""),
        llm_max_retries=1,
    )
    model, model_settings = answer_model(settings)
    assert model.model == "local-model"
    inner = model.models["route-1"]
    assert str(inner._client.base_url).rstrip("/") == "http://127.0.0.1:1234/v1"
    # Only the router retries: the client and the runner never multiply its attempts.
    assert inner._client.max_retries == 0 and model.policy.limits.max_retries == 1
    assert model_settings.retry is None
    assert model_settings.parallel_tool_calls is False and model_settings.temperature == 0


@pytest.mark.parametrize(
    "changes", [dict(llm_model_id=""), dict(llm_model_id="m", llm_api_style="lmstudio-native")]
)
def test_agent_needs_an_openai_compatible_model(changes):
    with pytest.raises(AnswerModelUnavailable):
        answer_model(Settings(_env_file=None, **changes))


def test_leaving_the_page_cancels_the_run_and_logs_it(monkeypatch):
    from recallcam_backend.routes import queries

    closed, started = [], threading.Event()
    monkeypatch.setattr(
        queries.history, "close_question", lambda _, __, result: closed.append(result)
    )

    class Slow:
        def run(self, body, caller, progress, query_id, *, events, cancel):
            events("tool", {"call_id": "c1", "tool": "search", "state": "running"})
            started.set()
            assert cancel.wait(5)  # the server noticed the browser left
            raise Cancelled([])

    request = MagicMock()
    request.is_disconnected = AsyncMock(return_value=False)
    body = InvestigationRequest(question="q", purpose="Test")

    async def leave_after_first_event():
        stream = queries._events(Slow(), body, CALLER, request, QUERY_ID)
        first = json.loads(await anext(stream))
        await stream.aclose()
        return first

    first = asyncio.run(leave_after_first_event())
    assert first["type"] == "tool" and first["seq"] == 0 and first["stream_version"] == "1.0"
    for _ in range(100):
        if closed:
            break
        time.sleep(0.05)
    assert isinstance(closed[0], queries.history.Stopped)


def test_arabic_sentences_are_streamed_one_by_one():
    first, second = "دخل شخص في الساعة 10:00:00 [c1]. ", "كان يحمل حقيبة ظهر حمراء [c1]."
    plan = PLAN.model_copy(update={"language": "ar"})
    recorder = Recorder()
    agent = AnswerAgent(chat_model(FakeLLM(first + second)), limits=AgentLimits(), clock=lambda: 0)
    ranked = RANKED.model_copy(update={"plan": plan})
    answer = agent.answer(QUERY_ID, plan, (), ranked, events=recorder)
    assert [e["delta"] for e in recorder.of("text")][0] == first
    assert answer.status == AnswerStatus.ANSWERED and answer.text == first + second
