"""The SDK model for the R08 answering agent, from the `LLM_*` settings.

Always an explicit OpenAI-compatible chat-completions model on the configured server(s):
the SDK never falls back to OpenAI's default endpoint or model, and needs no OpenAI cloud
key for a local server. Every model call goes through the same routing policy as the
HTTP client (`recallcam_shared.inference.llm_router`). The OpenAI client does no retries
of its own and the runner's opt-in retries stay off, so one failure is retried once, by
the router, within the call's budget.

The budget bounds the whole call: each attempt, each wait between attempts and each
event of a stream gets only the time that is left, so a slow server can never keep a
call past it.

A model call is one turn; the SDK runs tools between turns and sends their results with
the next one. Moving to another route therefore never repeats a tool. A stream is only
moved before its first event: once anything was received, a failure ends the call and
the agent reports it.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import openai
from agents import ModelSettings, OpenAIChatCompletionsModel
from agents.models.interface import Model
from openai import AsyncOpenAI
from openai.types.shared import Reasoning

from recallcam_shared.inference.llm_router import (
    Attempts,
    Failure,
    LLMError,
    LLMErrorCode,
    Route,
    RoutePolicy,
    failure_of_status,
    policy_for,
    transient,
)
from recallcam_shared.model_observations import observe
from recallcam_shared.settings import Settings

LOCAL_PLACEHOLDER_KEY = "not-needed"  # local servers ignore it; the client requires a value


class AnswerModelUnavailable(ValueError):
    """The settings cannot run the agent."""


class RoutedChatModel(Model):
    """An SDK `Model` that sends each turn to an eligible route of the shared policy."""

    def __init__(
        self,
        policy: RoutePolicy,
        *,
        budget_seconds: float,
        models: dict[str, Model] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        settings: Settings | None = None,
    ) -> None:
        self.policy = policy
        self.budget = budget_seconds
        self.models = models or {
            route.name: _sdk_model(route, budget_seconds) for route in policy.routes
        }
        self.model = policy.routes[0].model_id  # updated to the route that answered
        self._clock = clock
        self._sleep = sleep
        self._settings = settings if models is None else None

    async def get_response(self, *args: Any, **kwargs: Any) -> Any:
        try:
            result = await self._get_response(*args, **kwargs)
        except Exception as error:
            if self._settings is not None:
                observe(self._settings, "llm", False, error_code=_health_error(error))
            raise
        if self._settings is not None:
            observe(self._settings, "llm", True)
        return result

    async def _get_response(self, *args: Any, **kwargs: Any) -> Any:
        attempts = self.policy.start(self.budget, self._clock)
        route = attempts.first()
        while True:
            try:
                async with _bounded(attempts):
                    response = await self.models[route.name].get_response(*args, **kwargs)
            except _OutOfTime:
                raise _timeout() from None
            except Exception as error:  # noqa: BLE001 - classified below; others re-raised
                failure = _failure(error)
                if failure is None:
                    raise
                route = await self._next(attempts, failure)
                continue
            self.model = route.model_id
            return response

    async def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        received = False
        try:
            async for event in self._stream_response(*args, **kwargs):
                received = True
                yield event
        except Exception as error:
            if self._settings is not None:
                observe(self._settings, "llm", False, error_code=_health_error(error))
            raise
        if self._settings is not None:
            observe(
                self._settings, "llm", received, error_code=None if received else "EMPTY_RESPONSE"
            )

    async def _stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        attempts = self.policy.start(self.budget, self._clock)
        route = attempts.first()
        while True:
            started = False
            events = aiter(self.models[route.name].stream_response(*args, **kwargs))
            try:
                while True:
                    async with _bounded(attempts):
                        event = await anext(events, _END)
                    if event is _END:
                        return
                    if not started:
                        started = True
                        self.model = route.model_id
                    yield event
            except _OutOfTime:
                raise _timeout() from None
            except Exception as error:  # noqa: BLE001
                failure = _failure(error)
                if failure is None or started:
                    # Something reached the agent already: never restart it silently.
                    raise
                route = await self._next(attempts, failure)
            finally:
                await _close(events)

    async def _next(self, attempts: Attempts, failure: Failure) -> Route:
        try:
            route, delay = attempts.after(failure)
        except LLMError as final:
            raise final from None  # sanitized; the provider's error body stays behind
        if delay:
            await self._sleep(delay)
        return route

    async def close(self) -> None:
        for model in self.models.values():
            await model.close()


_END = object()  # the stream has no more events


class _OutOfTime(Exception):
    """The call's budget ran out during an attempt."""


@asynccontextmanager
async def _bounded(attempts: Attempts) -> AsyncIterator[None]:
    """Run the block within the time the call has left; raise `_OutOfTime` after."""
    remaining = attempts.remaining()
    if remaining <= 0:
        raise _OutOfTime
    limit = asyncio.timeout(remaining)
    try:
        async with limit:
            yield
    except TimeoutError:
        if limit.expired():
            raise _OutOfTime from None
        raise  # not this deadline: classified like any other error


def _timeout() -> LLMError:
    return LLMError(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")


async def _close(events: AsyncIterator[Any]) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        await close()


def _health_error(error: Exception) -> str:
    if isinstance(error, LLMError):
        return error.code.value
    failure = _failure(error)
    return failure.error.code.value if failure else "INVALID_RESPONSE"


class ChatModel(OpenAIChatCompletionsModel):
    """The SDK's chat model, able to read several tool calls in one streamed turn.

    The SDK joins the pieces of a streamed call by `index`. Gemini sends whole calls with
    no `index` and one shared `id`, even with `parallel_tool_calls=False` (measured on
    23 December 2026): their arguments became one unreadable call and the question failed.
    """

    async def _fetch_response(self, *args: Any, **kwargs: Any) -> Any:
        fetched = await super()._fetch_response(*args, **kwargs)
        if isinstance(fetched, tuple):
            response, stream = fetched
            return response, _SeparateCalls(stream)
        return fetched


class _SeparateCalls:
    """A provider stream where each unnumbered tool call gets its own index and id."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def __getattr__(self, name: str) -> Any:  # the SDK also closes the stream
        return getattr(self._stream, name)

    async def __aiter__(self) -> AsyncIterator[Any]:
        ids: list[str] = []
        async for chunk in self._stream:
            for choice in chunk.choices:
                for call in (choice.delta and choice.delta.tool_calls) or []:
                    if call.index is not None:
                        continue  # numbered by the provider, as the protocol requires
                    if call.function and call.function.name:  # a new call, not a next piece
                        if not call.id or call.id in ids:
                            call.id = f"{call.id or 'call'}-{len(ids) + 1}"
                        ids.append(call.id)
                    call.index = max(len(ids) - 1, 0)
            yield chunk


def _sdk_model(route: Route, budget: float) -> OpenAIChatCompletionsModel:
    client = AsyncOpenAI(
        base_url=route.base_url,
        api_key=route.api_key.get_secret_value() or LOCAL_PLACEHOLDER_KEY,
        timeout=budget,
        max_retries=0,  # the router retries; never multiply both
    )
    return ChatModel(model=route.model_id, openai_client=client)


def _failure(error: Exception) -> Failure | None:
    """What the router should do with an OpenAI client error; None for anything else."""
    if isinstance(error, openai.APIStatusError):
        response = getattr(error, "response", None)
        try:
            body = response.json() if response is not None else error.body
        except Exception:  # noqa: BLE001 - a non-JSON error body
            body = error.body
        return failure_of_status(error.status_code, getattr(response, "headers", None), body)
    if isinstance(error, openai.APITimeoutError):
        return transient(LLMErrorCode.TIMEOUT, "The LLM did not answer in time.")
    if isinstance(error, openai.APIConnectionError):
        return transient(LLMErrorCode.UNAVAILABLE, "Cannot reach the LLM service.")
    return None


def answer_model(
    settings: Settings, policy: RoutePolicy | None = None
) -> tuple[RoutedChatModel, ModelSettings]:
    if settings.llm_api_style != "openai-compatible":
        raise AnswerModelUnavailable("The answering agent needs LLM_API_STYLE=openai-compatible.")
    if not settings.llm_router_enabled and not settings.llm_model_id:
        raise AnswerModelUnavailable("Set LLM_MODEL_ID to the served text model.")
    try:
        policy = policy or policy_for(settings)
    except LLMError as error:  # the routes are incomplete or not approved
        raise AnswerModelUnavailable(str(error)) from None
    model = RoutedChatModel(policy, budget_seconds=settings.llm_timeout_seconds, settings=settings)
    effort = settings.query_reasoning_effort
    model_settings = ModelSettings(
        temperature=0,
        max_tokens=settings.llm_max_output_tokens,
        parallel_tool_calls=False,
        reasoning=Reasoning(effort=effort) if effort else None,
        # retry stays None: the runner's opt-in model retries would multiply the router's.
    )
    return model, model_settings
