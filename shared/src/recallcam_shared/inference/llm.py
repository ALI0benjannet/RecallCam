"""R08 text-LLM HTTP adapter with normalized replies and bounded retries.

Used by the online agent and query planner, and available to the P12 summary stage.
The model always runs in a separate service. Provider payloads never leave this module,
and errors never contain prompts, response bodies or credentials.
"""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

import httpx

from recallcam_shared.settings import Settings

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
CONNECT_TIMEOUT_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 8.0
_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL)


class LLMErrorCode(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"
    AUTHENTICATION = "AUTHENTICATION"
    REJECTED = "REJECTED"  # the provider refused the request; retrying cannot help
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID_RESPONSE = "INVALID_RESPONSE"


class LLMError(RuntimeError):
    def __init__(self, code: LLMErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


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
    """OpenAI-compatible chat completions (LM Studio, vLLM, Ollama and similar servers)."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not settings.llm_model_id.strip():
            raise LLMError(LLMErrorCode.NOT_CONFIGURED, "Set LLM_MODEL_ID to a served model.")
        if settings.llm_api_style != "openai-compatible":
            # Only the protocol that carries application-defined tools has an adapter.
            raise LLMError(
                LLMErrorCode.NOT_CONFIGURED,
                "The text LLM needs LLM_API_STYLE=openai-compatible and a base URL ending in /v1.",
            )
        self.model = settings.llm_model_id.strip()
        self._url = str(settings.llm_base_url).rstrip("/") + "/chat/completions"
        self._timeout = settings.llm_timeout_seconds
        self._max_retries = settings.llm_max_retries
        self._max_output_tokens = settings.llm_max_output_tokens
        self._sleep = sleep
        self._clock = clock
        key = settings.llm_api_key.get_secret_value()
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {key}"} if key else {}, transport=transport
        )

    def close(self) -> None:
        self._http.close()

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
            "model": self.model,
            "messages": [_message(message) for message in messages],
            "temperature": 0,
            "max_tokens": self._max_output_tokens,
            "stream": False,
        }

    def _request(self, payload: dict[str, Any], timeout: float | None) -> LLMReply:
        budget = self._timeout if timeout is None else min(timeout, self._timeout)
        deadline = self._clock() + budget
        attempt = 0
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise LLMError(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")
            retry_after = None
            try:
                response = self._http.post(
                    self._url,
                    json=payload,
                    timeout=httpx.Timeout(
                        remaining, connect=min(CONNECT_TIMEOUT_SECONDS, remaining)
                    ),
                )
            except httpx.ConnectTimeout:
                error = LLMError(LLMErrorCode.UNAVAILABLE, "Cannot connect to the LLM service.")
            except httpx.TimeoutException:
                error = LLMError(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")
            except httpx.TransportError:
                error = LLMError(LLMErrorCode.UNAVAILABLE, "Cannot reach the LLM service.")
            else:
                if response.status_code == 200:
                    return self._reply(response)
                error = _status_error(response.status_code)
                if response.status_code not in RETRYABLE_STATUS:
                    raise error
                retry_after = _retry_after(response)

            if attempt >= self._max_retries:
                raise error
            delay = min(retry_after or 0.5 * 2**attempt, MAX_BACKOFF_SECONDS)
            if self._clock() + delay >= deadline:
                raise error
            self._sleep(delay)
            attempt += 1

    def _reply(self, response: httpx.Response) -> LLMReply:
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
            model = str(body.get("model") or self.model)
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


def _status_error(status: int) -> LLMError:
    if status in (401, 403):
        return LLMError(LLMErrorCode.AUTHENTICATION, "The LLM service refused LLM_API_KEY.")
    if status in RETRYABLE_STATUS:
        return LLMError(LLMErrorCode.UNAVAILABLE, f"The LLM service returned HTTP {status}.")
    return LLMError(
        LLMErrorCode.REJECTED,
        f"The LLM service returned HTTP {status}; check LLM_BASE_URL and LLM_MODEL_ID.",
    )


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "")
    return float(value) if value.isdecimal() else None
