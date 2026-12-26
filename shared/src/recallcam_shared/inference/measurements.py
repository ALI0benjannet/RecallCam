"""Opt-in, execution-local HTTP measurements. Never retain inference content or URLs."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from recallcam_shared.processing_metrics import ModelCallTotals

_receiver: ContextVar[Callable | None] = ContextVar("model_call_receiver", default=None)


@contextmanager
def collect_model_calls(receiver: Callable) -> Iterator[None]:
    token = _receiver.set(receiver)
    try:
        yield
    finally:
        _receiver.reset(token)


def token_count(value: object) -> int | None:
    # Booleans, fractional/negative counts and arbitrary strings are not usage data.
    return value if type(value) is int and 0 <= value <= 10**12 else None


@dataclass
class CallResult:
    succeeded: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None

    def usage(self, body: object, *, native: bool = False) -> None:
        if not isinstance(body, dict):
            return
        usage = body.get("stats" if native else "usage")
        if not isinstance(usage, dict):
            return
        self.input_tokens = token_count(
            usage.get("total_input_tokens" if native else "prompt_tokens")
        )
        self.output_tokens = token_count(
            usage.get("total_output_tokens" if native else "completion_tokens")
        )


@contextmanager
def measure_call(role: Literal["vlm", "llm"], *, clock=time.monotonic) -> Iterator[CallResult]:
    """One physical HTTP attempt, including decode, excluding retries' backoff waits."""
    receiver = _receiver.get()
    result = CallResult()
    start = clock() if receiver else None
    try:
        yield result
    finally:
        if receiver:
            try:
                elapsed = max(0, clock() - start)
                receiver(
                    ModelCallTotals(
                        role=role,
                        requests=1,
                        failures=int(not result.succeeded),
                        elapsed_seconds=elapsed,
                        max_latency_seconds=elapsed,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        input_usage_requests=int(result.input_tokens is not None),
                        output_usage_requests=int(result.output_tokens is not None),
                    )
                )
            except Exception:
                pass  # Monitoring must not cause inference failure or mask its exception.
