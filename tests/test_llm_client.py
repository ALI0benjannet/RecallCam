"""R08 LLM adapter checks against mocked HTTP responses; no model is called."""

import json

import httpx
import pytest

from recallcam_shared.inference.llm import (
    ChatMessage,
    HttpLLMClient,
    LLMError,
    LLMErrorCode,
    ToolCall,
    ToolSpec,
)
from recallcam_shared.settings import Settings

KEY = "test-only-llm-key"
USER = [ChatMessage("user", "private question")]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def completion(content=None, tool_calls=None, finish_reason="stop"):
    message = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    body = {
        "model": "served-model",
        "choices": [{"message": message, "finish_reason": finish_reason}],
    }
    return httpx.Response(200, json=body)


def client(*steps, clock=None, **overrides):
    """Each step is a response, an exception, or a function of the request. The last repeats."""
    clock = clock or Clock()
    requests = []

    def handler(request):
        requests.append(request)
        step = steps[min(len(requests), len(steps)) - 1]
        if callable(step):
            step = step(request)
        if isinstance(step, Exception):
            raise step
        return step

    values = {
        "llm_model_id": "test-model",
        "llm_api_key": KEY,
        "llm_base_url": "http://127.0.0.1:1234/v1",
    } | overrides
    llm = HttpLLMClient(
        Settings(_env_file=None, **values),
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock,
    )
    return llm, requests


def test_chat_request_and_text_reply():
    llm, requests = client(completion("<think>hidden</think>\nBonjour [c1]."))
    reply = llm.chat(USER)
    assert (reply.text, reply.model, reply.tool_calls) == ("Bonjour [c1].", "served-model", ())
    request = requests[0]
    assert str(request.url) == "http://127.0.0.1:1234/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "test-model" and body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": "private question"}]
    assert "tools" not in body


def test_no_authorization_header_without_key():
    llm, requests = client(completion("ok"), llm_api_key="")
    llm.chat(USER)
    assert "authorization" not in requests[0].headers


@pytest.mark.parametrize("arguments", ['{"text": "red bag"}', {"text": "red bag"}])
def test_tool_calls_round_trip(arguments):
    raw = [{"id": "a1", "type": "function", "function": {"name": "find", "arguments": arguments}}]
    llm, requests = client(completion(None, raw, "tool_calls"), completion("ok"))
    spec = ToolSpec("find", "Find clips", {"type": "object"})
    reply = llm.chat(USER, tools=[spec])
    assert reply.tool_calls == (ToolCall("a1", "find", '{"text": "red bag"}'),)
    assert json.loads(requests[0].content)["tools"][0]["function"]["name"] == "find"

    llm.chat(
        [*USER, ChatMessage("assistant", "", reply.tool_calls), ChatMessage("tool", "{}", (), "a1")]
    )
    sent = json.loads(requests[1].content)["messages"]
    assert sent[1]["tool_calls"][0]["function"]["arguments"] == '{"text": "red bag"}'
    assert sent[2] == {"role": "tool", "content": "{}", "tool_call_id": "a1"}


def test_complete_json_sends_schema_for_the_planner():
    llm, requests = client(completion('{"a": 1}'))
    schema = {"type": "object"}
    assert llm.complete_json(system="s", user="u", json_schema=schema) == '{"a": 1}'
    body = json.loads(requests[0].content)
    assert body["response_format"]["json_schema"]["schema"] == schema
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


@pytest.mark.parametrize(
    "first", [httpx.Response(503), httpx.Response(429), httpx.ConnectError("refused")]
)
def test_transient_failure_is_retried(first):
    llm, requests = client(first, completion("ok"))
    assert llm.chat(USER).text == "ok"
    assert len(requests) == 2


def test_retries_are_bounded():
    llm, requests = client(httpx.Response(500), llm_max_retries=2)
    with pytest.raises(LLMError) as caught:
        llm.chat(USER)
    assert caught.value.code == LLMErrorCode.UNAVAILABLE
    assert len(requests) == 3


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, LLMErrorCode.REJECTED),
        (404, LLMErrorCode.REJECTED),
        (401, LLMErrorCode.AUTHENTICATION),
        (302, LLMErrorCode.REJECTED),
    ],
)
def test_permanent_failure_is_not_retried_and_leaks_nothing(status, code):
    llm, requests = client(httpx.Response(status, text=f"private question {KEY}"))
    with pytest.raises(LLMError) as caught:
        llm.chat(USER)
    assert caught.value.code == code and len(requests) == 1
    assert KEY not in str(caught.value) and "private" not in str(caught.value)


def test_timeout_covers_every_attempt():
    clock = Clock()

    def slow(request):
        allowed = request.extensions["timeout"]["read"]
        clock.now += min(6, allowed)
        return httpx.ReadTimeout("slow") if allowed <= 6 else httpx.Response(503)

    llm, requests = client(slow, clock=clock, llm_max_retries=5)
    with pytest.raises(LLMError) as caught:
        llm.chat(USER, timeout=10)
    assert caught.value.code == LLMErrorCode.TIMEOUT
    assert len(requests) == 2 and clock.now <= 10


def test_long_retry_after_fails_instead_of_exceeding_the_timeout():
    llm, requests = client(httpx.Response(429, headers={"retry-after": "30"}))
    with pytest.raises(LLMError) as caught:
        llm.chat(USER, timeout=5)
    assert caught.value.code == LLMErrorCode.RATE_LIMITED and len(requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json=[]),
        completion(""),
        completion("<think>only thoughts</think>"),
        completion("cut", finish_reason="length"),
    ],
)
def test_unusable_reply(response):
    llm, _ = client(response)
    with pytest.raises(LLMError) as caught:
        llm.chat(USER)
    assert caught.value.code == LLMErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("change", [{"llm_model_id": " "}, {"llm_api_style": "lmstudio-native"}])
def test_missing_configuration_is_explicit(change):
    with pytest.raises(LLMError) as caught:
        client(completion("ok"), **change)
    assert caught.value.code == LLMErrorCode.NOT_CONFIGURED
