"""R08 text-LLM HTTP adapter with normalized replies and bounded retries.

Used by the query planner and the P12 summary stage; the answering agent uses the same
routing policy through the SDK (see `llm_router`). The model always runs in a separate
service. Provider payloads never leave this module, and errors never contain prompts,
response bodies, credentials or project names.
"""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from recallcam_shared.inference.llm_router import (
    Failure,
    LLMError,
    LLMErrorCode,
    Route,
    RoutePolicy,
    failure_of_status,
    policy_for,
    transient,
)
from recallcam_shared.inference.measurements import measure_call
from recallcam_shared.model_observations import observe
from recallcam_shared.settings import Settings

__all__ = ["LLMError", "LLMErrorCode"]  # re-exported: callers import them from here

CONNECT_TIMEOUT_SECONDS = 5.0
_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str  # raw JSON text written by the model; validate before use


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class LLMReply:
    text: str
    model: str
    tool_calls: tuple[ToolCall, ...] = ()


class HttpLLMClient:
    """Stateless requests to a configured OpenAI-compatible chat-completions service."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        policy: RoutePolicy | None = None,
    ) -> None:
        if settings.llm_api_style != "openai-compatible":
            # Only the protocol that carries application-defined tools has an adapter.
            raise LLMError(
                LLMErrorCode.NOT_CONFIGURED,
                "The text LLM needs LLM_API_STYLE=openai-compatible and a base URL ending in /v1.",
            )
        self._policy = policy or policy_for(settings)
        self._settings = settings
        self._record_health = transport is None
        self.model = self._policy.routes[0].model_id
        self._timeout = settings.llm_timeout_seconds
        self._max_output_tokens = settings.llm_max_output_tokens
        self._sleep = sleep
        self._clock = clock
        self._http: dict[str, httpx.Client] = {}
        for route in self._policy.routes:
            key = route.api_key.get_secret_value()
            self._http[route.name] = httpx.Client(
                headers={"Authorization": f"Bearer {key}"} if key else {}, transport=transport
            )

    def close(self) -> None:
        for client in self._http.values():
            client.close()

    def __enter__(self) -> "HttpLLMClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        timeout: float | None = None,
    ) -> LLMReply:
        """Send one model turn. `timeout` covers every attempt and backoff of this call."""
        payload = self._payload(messages)
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]
        return self._request(payload, timeout)

    def complete_json(self, *, system: str, user: str, json_schema: dict) -> str:
        """Return the model's JSON text. This is the LLMClient port used by the R02 planner."""
        payload = self._payload([ChatMessage("system", system), ChatMessage("user", user)])
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "response", "schema": json_schema},
        }
        reply = self._request(payload, None)
        if not reply.text:
            raise LLMError(LLMErrorCode.INVALID_RESPONSE, "The LLM returned no JSON text.")
        return reply.text

    def _payload(self, messages: list[ChatMessage]) -> dict[str, Any]:
        return {
            "messages": [_message(message) for message in messages],
            "temperature": 0,
            "max_tokens": self._max_output_tokens,
            "stream": False,
        }

    def _request(self, payload: dict[str, Any], timeout: float | None) -> LLMReply:
        try:
            reply = self._request_once(payload, timeout)
        except LLMError as error:
            if self._record_health:
                observe(self._settings, "llm", False, error_code=error.code.value)
            raise
        except Exception:
            if self._record_health:
                observe(self._settings, "llm", False, error_code="REQUEST_FAILED")
            raise
        if self._record_health:
            observe(self._settings, "llm", True)
        return reply

    def _request_once(self, payload: dict[str, Any], timeout: float | None) -> LLMReply:
        budget = self._timeout if timeout is None else min(timeout, self._timeout)
        attempts = self._policy.start(budget, self._clock)
        route = attempts.first()
        while True:
            remaining = attempts.remaining()
            if remaining <= 0:
                raise LLMError(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")
            try:
                return self._send(route, payload, remaining)
            except _Failed as failed:
                route, delay = attempts.after(failed.failure)  # raises once out of options
            if delay:
                self._sleep(delay)

    def _send(self, route: Route, payload: dict[str, Any], remaining: float) -> LLMReply:
        with measure_call("llm") as measurement:
            return self._send_measured(route, payload, remaining, measurement)

    def _send_measured(self, route, payload, remaining, measurement) -> LLMReply:
        try:
            response = self._http[route.name].post(
                route.base_url + "/chat/completions",
                json={"model": route.model_id, **payload},
                timeout=httpx.Timeout(remaining, connect=min(CONNECT_TIMEOUT_SECONDS, remaining)),
            )
        except httpx.ConnectTimeout:
            raise _Failed(
                transient(LLMErrorCode.UNAVAILABLE, "Cannot connect to the LLM service.")
            ) from None
        except httpx.TimeoutException:
            raise _Failed(
                transient(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")
            ) from None
        except httpx.TransportError:
            raise _Failed(
                transient(LLMErrorCode.UNAVAILABLE, "Cannot reach the LLM service.")
            ) from None
        measurement.usage(_body(response))
        if response.status_code == 200:
            reply = self._reply(response, route)
            measurement.succeeded = True
            return reply
        raise _Failed(failure_of_status(response.status_code, response.headers, _body(response)))

    def _reply(self, response: httpx.Response, route: Route) -> LLMReply:
        try:
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
            calls = tuple(
                ToolCall(
                    call_id=str(call.get("id") or f"call_{index}"),
                    name=str(call["function"]["name"]),
                    arguments=_arguments(call["function"].get("arguments")),
                )
                for index, call in enumerate(message.get("tool_calls") or [])
            )
            content = message.get("content") or ""
            if not isinstance(content, str):
                raise TypeError("content must be text")
            model = str(body.get("model") or route.model_id)
            truncated = choice.get("finish_reason") == "length"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise LLMError(
                LLMErrorCode.INVALID_RESPONSE, "The LLM service returned an unexpected payload."
            ) from error
        if truncated:
            raise LLMError(
                LLMErrorCode.INVALID_RESPONSE,
                "The LLM output was cut off; raise LLM_MAX_OUTPUT_TOKENS.",
            )
        text = _THINKING.sub("", content).strip()
        if not text and not calls:
            raise LLMError(LLMErrorCode.INVALID_RESPONSE, "The LLM returned an empty reply.")
        return LLMReply(text=text, model=model, tool_calls=calls)


def _message(message: ChatMessage) -> dict[str, Any]:
    data: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        data["tool_calls"] = [
            {
                "id": call.call_id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    return data


def _arguments(value: object) -> str:
    # The protocol uses a JSON string; some compatible servers return an object instead.
    if value is None or value == "":
        return "{}"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class _Failed(Exception):
    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.error.code.value)
        self.failure = failure


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
