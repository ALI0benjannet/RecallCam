"""P17 HTTP accounting against mocked providers; no model-quality or speed claims."""

import json

import httpx
import pytest
from test_llm_client import client as llm_client
from test_llm_client import completion
from test_vlm_client import client as vlm_client
from test_vlm_client import describe, native

from recallcam_shared.inference.llm import ChatMessage, LLMError
from recallcam_shared.inference.measurements import collect_model_calls, measure_call
from recallcam_shared.inference.vlm import VLMError
from recallcam_shared.processing_metrics import merge_model_calls


def test_retries_and_missing_usage_are_distinct_physical_attempts():
    body = completion("private answer").json()
    body["usage"] = {"prompt_tokens": 12, "completion_tokens": 0}
    client, _ = llm_client(httpx.Response(503), httpx.Response(200, json=body))
    events = []
    with client, collect_model_calls(events.append):
        assert client.chat([ChatMessage("user", "secret prompt")]).text == "private answer"
    assert len(events) == 2
    assert [event.failures for event in events] == [1, 0]
    totals = merge_model_calls([events])[0]
    assert totals.requests == 2 and totals.failures == 1
    assert totals.input_tokens == 12 and totals.output_tokens == 0
    assert totals.input_usage_requests == totals.output_usage_requests == 1
    assert "secret" not in totals.model_dump_json() and "private" not in totals.model_dump_json()


@pytest.mark.parametrize("response", [httpx.Response(401), httpx.Response(200, json={})])
def test_failed_and_invalid_responses_count_once(response):
    client, _ = llm_client(response)
    events = []
    with client, collect_model_calls(events.append), pytest.raises(LLMError):
        client.chat([ChatMessage("user", "private")])
    assert len(events) == 1 and events[0].failures == 1


def test_vlm_transport_retry_and_native_usage_are_recorded():
    client, _ = vlm_client(
        httpx.ReadTimeout("secret endpoint"),
        native(stats={"total_input_tokens": 20, "total_output_tokens": 3}),
        vlm_max_retries=1,
    )
    client._sleep = lambda _: None
    events = []
    with client, collect_model_calls(events.append):
        describe(client)
    assert [e.failures for e in events] == [1, 0]
    assert events[1].input_tokens == 20 and events[1].output_tokens == 3
    assert "secret" not in json.dumps([e.model_dump() for e in events])


def test_vlm_compatible_invalid_reply_still_preserves_reported_usage():
    client, _ = vlm_client(
        httpx.Response(200, json={"usage": {"prompt_tokens": 8, "completion_tokens": 2}}),
        vlm_api_style="openai-compatible",
    )
    events = []
    with client, collect_model_calls(events.append), pytest.raises(VLMError):
        describe(client)
    assert events[0].failures == 1 and events[0].input_tokens == 8


@pytest.mark.parametrize("invalid", [True, -1, 3.5, "4", float("inf"), 10**13, None])
def test_malformed_usage_never_becomes_zero_or_changes_success(invalid):
    events = []
    with collect_model_calls(events.append):
        with measure_call("vlm") as result:
            result.usage({"usage": {"prompt_tokens": invalid, "completion_tokens": 5}})
            result.succeeded = True
    assert events[0].input_tokens is None and events[0].input_usage_requests == 0
    assert events[0].output_tokens == 5 and events[0].failures == 0


def test_scopes_reset_and_failure_of_receiver_cannot_mask_inference():
    outer, inner = [], []
    now = iter([2.0, 5.0])
    with collect_model_calls(outer.append):
        with collect_model_calls(inner.append), measure_call("llm", clock=lambda: next(now)):
            pass
        with measure_call("vlm") as result:
            result.succeeded = True
    with measure_call("llm"):
        pass
    assert len(outer) == len(inner) == 1
    assert inner[0].elapsed_seconds == inner[0].max_latency_seconds == 3
    with collect_model_calls(lambda _: 1 / 0), pytest.raises(ValueError, match="inference"):
        with measure_call("llm"):
            raise ValueError("inference")
