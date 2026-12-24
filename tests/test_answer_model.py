"""The agent's SDK model over a provider's raw stream. No request leaves the test."""

import json

import httpx
import pytest
from openai import AsyncOpenAI
from test_answer_agent import PLAN, QUERY_ID, RANKED, FixtureSearch

from recallcam_backend.query.agent import AgentLimits, AnswerAgent
from recallcam_backend.query.answer_model import ChatModel, answer_model
from recallcam_shared.contracts.answer import AnswerStatus, ToolOutcome
from recallcam_shared.settings import Settings

URL = "https://llm.example.test/v1"


def stream(*deltas):
    """A chat-completions event stream with one chunk per delta."""

    def chunk(delta, finish=None):
        choice = {"index": 0, "delta": {"role": "assistant"} | delta, "finish_reason": finish}
        body = {"id": "r", "object": "chat.completion.chunk", "created": 0, "model": "gemini-x"}
        return f"data: {json.dumps(body | {'choices': [choice]})}\n\n"

    return "".join(map(chunk, deltas)) + chunk({}, "stop") + "data: [DONE]\n\n"


def answer_from(tool, *replies, settings=None):
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text=replies[len(requests) - 1]
        )

    client = AsyncOpenAI(
        base_url=URL,
        api_key="fake",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    model = ChatModel(model="gemini-x", openai_client=client)
    agent = AnswerAgent(model, model_settings=settings, limits=AgentLimits(), clock=lambda: 0.0)
    return agent.answer(QUERY_ID, PLAN, [tool], RANKED), requests


def gemini_call(text):
    """As received on 23 December 2026: a whole call, no index, the same id every time."""
    function = {"name": "search_chunks", "arguments": json.dumps({"text": text})}
    return {"id": "call_585512476", "type": "function", "function": function}


def check_three_calls(first_turn):
    tool = FixtureSearch()
    answer, requests = answer_from(tool, first_turn, stream({"content": "Entrée [c1]."}))
    assert [text for text, _ in tool.calls] == ["red backpack", "blue bag", "black coat"]
    assert [t.outcome for t in answer.tool_calls] == [ToolOutcome.OK] * 3
    assert answer.status == AnswerStatus.ANSWERED
    # The next turn replays each call with its own id, readable arguments and result.
    messages = requests[1]["messages"]
    replayed = [c for m in messages for c in m.get("tool_calls") or []]
    ids = [c["id"] for c in replayed]
    assert len(set(ids)) == 3
    assert [json.loads(c["function"]["arguments"])["text"] for c in replayed] == [
        "red backpack",
        "blue bag",
        "black coat",
    ]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ids


def test_several_gemini_calls_in_one_turn_stay_separate():
    calls = [gemini_call(text) for text in ("red backpack", "blue bag", "black coat")]
    check_three_calls(stream(*({"tool_calls": [call]} for call in calls)))
    check_three_calls(stream({"tool_calls": calls}))  # also when one chunk holds them all


def test_numbered_pieces_are_joined_as_the_protocol_says():
    tool = FixtureSearch()
    whole = json.dumps({"text": "red backpack"})
    first = {"name": "search_chunks", "arguments": whole[:9]}
    pieces = [
        {"index": 0, "id": "call_a", "type": "function", "function": first},
        {"index": 0, "function": {"arguments": whole[9:]}},
    ]
    answer, requests = answer_from(
        tool,
        stream(*({"tool_calls": [piece]} for piece in pieces)),
        stream({"content": "Entrée [c1]."}),
    )
    assert [text for text, _ in tool.calls] == ["red backpack"]
    assert answer.status == AnswerStatus.ANSWERED
    assert requests[1]["messages"][-1]["tool_call_id"] == "call_a"


@pytest.mark.parametrize("effort", ["low", ""])
def test_reasoning_effort_is_sent_only_when_configured(effort):
    configured = Settings(
        _env_file=None, llm_base_url=URL, llm_model_id="gemini-x", query_reasoning_effort=effort
    )
    _, model_settings = answer_model(configured)
    answer, requests = answer_from(
        FixtureSearch(), stream({"content": "Entrée [c1]."}), settings=model_settings
    )
    assert answer.status == AnswerStatus.ANSWERED
    assert requests[0].get("reasoning_effort") == (effort or None)
