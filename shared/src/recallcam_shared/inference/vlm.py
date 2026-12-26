"""Stateless image requests to an externally served VLM. No model weights are loaded here."""

import base64
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit

import httpx

from recallcam_shared.inference.measurements import measure_call
from recallcam_shared.model_observations import observe
from recallcam_shared.settings import Settings


class VLMErrorCode(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"
    INVALID_INPUT = "INVALID_INPUT"
    AUTHENTICATION = "AUTHENTICATION"
    REJECTED = "REJECTED"
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID_RESPONSE = "INVALID_RESPONSE"


class VLMError(RuntimeError):
    def __init__(self, code: VLMErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class VLMImage:
    data: bytes = field(repr=False)
    media_type: str = "image/jpeg"


@dataclass(frozen=True)
class VLMReply:
    text: str
    model: str
    elapsed_seconds: float
    instance_id: str | None = None
    tokens_per_second: float | None = None
    time_to_first_token_seconds: float | None = None
    output_tokens: float | None = None


def _metric(value: object) -> float | None:
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) and value >= 0 else None
    return None


class HttpVLMClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._record_health = transport is None
        self.model = settings.vlm_model_id.strip()
        if not self.model:
            raise VLMError(VLMErrorCode.NOT_CONFIGURED, "Set VLM_MODEL_ID to a served model.")
        base = str(settings.vlm_base_url).rstrip("/")
        path = urlsplit(base).path.rstrip("/")
        self.style = settings.vlm_api_style
        wrong_path = path.endswith(("/api/v1/chat", "/chat/completions"))
        if wrong_path or urlsplit(base).query or urlsplit(base).fragment:
            raise VLMError(
                VLMErrorCode.NOT_CONFIGURED,
                "Configure the API base URL, without a chat endpoint, query or fragment.",
            )
        suffix = "/api/v1/chat" if self.style == "lmstudio-native" else "/chat/completions"
        self._url = base + suffix
        self._settings, self._sleep, self._clock = settings, sleep, clock
        key = settings.vlm_api_key.get_secret_value()
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {key}"} if key else {},
            transport=transport,
            follow_redirects=False,
        )

    def __enter__(self) -> "HttpVLMClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    @property
    def max_frames(self) -> int:
        return self._settings.vlm_max_frames

    def image_data_url(self, image: VLMImage) -> str:
        if not isinstance(image.data, bytes):
            raise VLMError(VLMErrorCode.INVALID_INPUT, "Image data must contain bytes.")
        valid = (image.media_type == "image/jpeg" and image.data.startswith(b"\xff\xd8\xff")) or (
            image.media_type == "image/png" and image.data.startswith(b"\x89PNG\r\n\x1a\n")
        )
        if not valid or len(image.data) > self._settings.vlm_max_image_bytes:
            raise VLMError(VLMErrorCode.INVALID_INPUT, "Supply a bounded JPEG or PNG image.")
        return f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"

    def describe(
        self,
        *,
        system: str,
        prompt: str,
        images: Sequence[VLMImage],
        timeout_seconds: float | None = None,
    ) -> VLMReply:
        try:
            reply = self._describe(
                system=system, prompt=prompt, images=images, timeout_seconds=timeout_seconds
            )
        except VLMError as error:
            if self._record_health and error.code != VLMErrorCode.INVALID_INPUT:
                observe(self._settings, "vlm", False, error_code=error.code.value)
            raise
        except Exception:
            if self._record_health:
                observe(self._settings, "vlm", False, error_code="REQUEST_FAILED")
            raise
        if self._record_health:
            observe(self._settings, "vlm", True)
        return reply

    def _describe(
        self,
        *,
        system: str,
        prompt: str,
        images: Sequence[VLMImage],
        timeout_seconds: float | None = None,
    ) -> VLMReply:
        budget = self._settings.vlm_timeout_seconds
        if timeout_seconds is not None:
            if (
                isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0
            ):
                raise VLMError(VLMErrorCode.INVALID_INPUT, "Supply a positive finite time budget.")
            budget = min(budget, timeout_seconds)
        if (
            not system.strip()
            or not prompt.strip()
            or not 1 <= len(images) <= self._settings.vlm_max_frames
        ):
            raise VLMError(
                VLMErrorCode.INVALID_INPUT, "Supply a prompt and a bounded frame selection."
            )
        urls = [self.image_data_url(image) for image in images]
        payload = {"model": self.model, "stream": False, "temperature": 0}
        if self.style == "lmstudio-native":
            payload.update(
                system_prompt=system,
                store=False,
                integrations=[],
                max_output_tokens=self._settings.vlm_max_output_tokens,
                input=[{"type": "text", "content": prompt}]
                + [{"type": "image", "data_url": url} for url in urls],
            )
        else:
            payload.update(
                max_tokens=self._settings.vlm_max_output_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": prompt}]
                        + [{"type": "image_url", "image_url": {"url": url}} for url in urls],
                    },
                ],
            )
        start = self._clock()
        deadline = start + budget
        for attempt in range(self._settings.vlm_max_retries + 1):
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise VLMError(VLMErrorCode.TIMEOUT, "The VLM time budget expired.")
            delay = min(0.5 * 2**attempt, 8)
            try:
                with measure_call("vlm") as measurement:
                    response = self._http.post(
                        self._url,
                        json=payload,
                        timeout=httpx.Timeout(remaining, connect=min(5, remaining)),
                    )
                    try:
                        if len(response.content) <= 1_048_576:
                            measurement.usage(
                                response.json(), native=self.style == "lmstudio-native"
                            )
                    except ValueError:
                        pass
                    if self._clock() >= deadline:
                        raise VLMError(VLMErrorCode.TIMEOUT, "The VLM time budget expired.")
                    if response.status_code == 200:
                        reply = self._reply(response, self._clock() - start)
                        measurement.succeeded = True
                        return reply
            except httpx.TimeoutException:
                error = VLMError(VLMErrorCode.TIMEOUT, "The VLM did not answer in time.")
            except httpx.TransportError:
                error = VLMError(VLMErrorCode.UNAVAILABLE, "Cannot reach the VLM service.")
            else:
                code = response.status_code
                if code in (401, 403):
                    raise VLMError(VLMErrorCode.AUTHENTICATION, "The VLM refused VLM_API_KEY.")
                if code not in (408, 429, 500, 502, 503, 504):
                    raise VLMError(
                        VLMErrorCode.REJECTED,
                        "The VLM rejected the request. Check its protocol and model ID.",
                    )
                error = VLMError(VLMErrorCode.UNAVAILABLE, f"The VLM returned HTTP {code}.")
                retry = response.headers.get("retry-after", "")
                if retry.isdecimal():
                    delay = min(float(retry), 8)
            if attempt == self._settings.vlm_max_retries or self._clock() + delay >= deadline:
                raise error from None
            self._sleep(delay)
        raise AssertionError("unreachable")

    def _reply(self, response: httpx.Response, elapsed: float) -> VLMReply:
        try:
            if len(response.content) > 1_048_576:
                raise ValueError
            body = response.json()
            if self.style == "lmstudio-native":
                output = body["output"]
                if not isinstance(output, list) or any(
                    item.get("type") not in ("message", "reasoning") for item in output
                ):
                    raise ValueError
                text = "\n".join(item["content"] for item in output if item["type"] == "message")
                stats = body.get("stats") or {}
                instance = body.get("model_instance_id")
            else:
                choice = body["choices"][0]
                message = choice["message"]
                if choice.get("finish_reason") != "stop" or message.get("tool_calls"):
                    raise ValueError
                text = message["content"]
                stats, instance = {}, None
            if not isinstance(text, str):
                raise ValueError
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
            if not text or "<think>" in text or len(text) > 16_000:
                raise ValueError
            reported_model = body.get("model", self.model)
            if not isinstance(reported_model, str) or not reported_model.strip():
                raise ValueError
            return VLMReply(
                text=text,
                model=reported_model.strip(),
                elapsed_seconds=elapsed,
                instance_id=instance if isinstance(instance, str) else None,
                tokens_per_second=_metric(stats.get("tokens_per_second")),
                time_to_first_token_seconds=_metric(stats.get("time_to_first_token_seconds")),
                output_tokens=_metric(stats.get("total_output_tokens")),
            )
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise VLMError(
                VLMErrorCode.INVALID_RESPONSE,
                "The VLM returned an empty, incomplete or invalid response.",
            ) from None
