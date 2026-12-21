"""Explicit, request-owned tiny generation probes. Never scheduled or run on page load."""

import time
from contextlib import contextmanager
from threading import Lock
from uuid import uuid4

import httpx

from recallcam_shared.inference.llm_router import (
    LLMError,
    LLMErrorCode,
    failure_of_status,
    policy_for,
    transient,
)
from recallcam_shared.model_observations import (
    ModelName,
    observation_key,
    observe,
    read_observation,
    redis_client,
)
from recallcam_shared.settings import Settings

PROMPT = "Reply OK."
MAX_OUTPUT_TOKENS = 8
_locks: dict[str, Lock] = {}
_locks_guard = Lock()
_RELEASE = (
    "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
)


@contextmanager
def _slot(settings, name):
    key = observation_key(settings, name) + ":checking"
    with _locks_guard:
        local = _locks.setdefault(key, Lock())
    if not local.acquire(blocking=False):
        yield False
        return
    client, acquired = None, False
    token = uuid4().hex
    try:
        try:
            client = redis_client(settings)
            acquired = bool(
                client.set(
                    key, token, nx=True, ex=int(settings.model_health_probe_timeout_seconds) + 15
                )
            )
        except Exception:
            # Still bound to one request per process if cross-process storage is unavailable.
            acquired = True
        yield acquired
    finally:
        if client is not None:
            if acquired:
                try:
                    client.eval(_RELEASE, 1, key, token)
                except Exception:
                    pass
            client.close()
        local.release()


def _llm(settings: Settings):
    if settings.llm_api_style != "openai-compatible":
        raise LLMError(
            LLMErrorCode.NOT_CONFIGURED, "Probe needs an OpenAI-compatible LLM endpoint."
        )
    # No transient retries for a probe. Routing/cooldowns still honor configured projects.
    configured = settings.model_copy(update={"llm_max_retries": 0})
    policy = policy_for(configured)
    attempts = policy.start(settings.model_health_probe_timeout_seconds, time.monotonic)
    try:
        route = attempts.first()
        with httpx.Client(follow_redirects=False) as client:
            while True:
                left = attempts.remaining()
                if left <= 0:
                    raise LLMError(LLMErrorCode.TIMEOUT, "Probe timed out.")
                try:
                    response = client.post(
                        route.base_url.rstrip("/") + "/chat/completions",
                        headers={"Authorization": "Bearer " + route.api_key.get_secret_value()},
                        json={
                            "model": route.model_id,
                            "messages": [{"role": "user", "content": PROMPT}],
                            "stream": False,
                            "temperature": 0,
                            "max_tokens": MAX_OUTPUT_TOKENS,
                        },
                        timeout=httpx.Timeout(left, connect=min(left, 5)),
                    )
                except httpx.TimeoutException:
                    failure = transient(LLMErrorCode.TIMEOUT, "Probe timed out.")
                except httpx.TransportError:
                    failure = transient(LLMErrorCode.UNAVAILABLE, "Probe unavailable.")
                else:
                    if response.status_code == 200:
                        try:
                            message = response.json()["choices"][0]["message"]
                            if not isinstance(message, dict):
                                raise ValueError("Invalid response")
                        except (ValueError, KeyError, TypeError, IndexError):
                            raise LLMError(
                                LLMErrorCode.INVALID_RESPONSE, "Invalid probe response."
                            ) from None
                        return
                    try:
                        body = response.json()
                    except ValueError:
                        body = None
                    failure = failure_of_status(response.status_code, response.headers, body)
                route, delay = attempts.after(failure)
                if delay:
                    time.sleep(min(delay, max(0, attempts.remaining())))
    finally:
        close = getattr(policy.cooldowns, "close", None)
        if close:
            close()


def _vlm(settings: Settings):
    if not settings.vlm_model_id.strip():
        raise LLMError(LLMErrorCode.NOT_CONFIGURED, "Set VLM_MODEL_ID before checking the service.")
    native = settings.vlm_api_style == "lmstudio-native"
    base = str(settings.vlm_base_url).rstrip("/")
    if native:
        body = {
            "model": settings.vlm_model_id,
            "input": PROMPT,
            "stream": False,
            "store": False,
            "integrations": [],
            "max_output_tokens": MAX_OUTPUT_TOKENS,
        }
        url = base + "/api/v1/chat"
    else:
        body = {
            "model": settings.vlm_model_id,
            "messages": [{"role": "user", "content": PROMPT}],
            "stream": False,
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        url = base + "/chat/completions"
    key = settings.vlm_api_key.get_secret_value()
    with httpx.Client(
        timeout=settings.model_health_probe_timeout_seconds, follow_redirects=False
    ) as client:
        response = client.post(
            url, json=body, headers={"Authorization": "Bearer " + key} if key else {}
        )
        response.raise_for_status()
        document = response.json()
        if native:
            if not isinstance(document.get("output"), list) or not document["output"]:
                raise ValueError("Invalid native model response")
        elif not isinstance(document.get("choices"), list) or not document["choices"]:
            raise ValueError("Invalid model response")


def check_model(settings: Settings, name: ModelName) -> dict:
    with _slot(settings, name) as acquired:
        if not acquired:
            return read_observation(settings, name) | {"check_in_progress": True}
        try:
            (_llm if name == "llm" else _vlm)(settings)
        except LLMError as error:
            observe(settings, name, False, source="manual", error_code=error.code.value)
        except httpx.HTTPStatusError as error:
            code = failure_of_status(error.response.status_code).error.code.value
            observe(settings, name, False, source="manual", error_code=code)
        except httpx.TimeoutException:
            observe(settings, name, False, source="manual", error_code="TIMEOUT")
        except ValueError:
            observe(settings, name, False, source="manual", error_code="INVALID_RESPONSE")
        except Exception:
            observe(settings, name, False, source="manual", error_code="REQUEST_FAILED")
        else:
            observe(settings, name, True, source="manual")
        return read_observation(settings, name) | {"check_in_progress": False}
