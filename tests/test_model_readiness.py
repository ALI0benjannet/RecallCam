"""LM Studio discovery and synthetic JIT warm-up; no live model calls."""

import json
import os
from concurrent.futures import Future
from unittest.mock import Mock

import httpx
from pydantic import SecretStr
from test_indexing_worker import Queue

from recallcam_shared.settings import Settings
from recallcam_worker.claims import claim_next
from recallcam_worker.model_readiness import ModelReadiness, idle_model_slot, warm_image


class MemoryRedis:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


def immediate(action):
    future = Future()
    try:
        future.set_result(action())
    except Exception as error:
        future.set_exception(error)
    return future


def harness(*, loaded=False, warm=True, idle=True):
    state = dict(loaded=loaded, down=False, fail_warm=False, missing=False)
    calls = []
    settings = Settings(
        _env_file=None,
        health_model_probes_enabled=True,
        vlm_startup_warmup_enabled=warm,
        vlm_model_id="gemini-3.5-flash-lite",
        vlm_api_style="lmstudio-native",
        vlm_base_url="http://lmstudio.test",
        llm_api_key="private-key",
        llm_base_url="http://text.test/v1",
        llm_model_id="",
    )

    def route(request):
        calls.append(request)
        if request.url.host == "lmstudio.test":
            assert "authorization" not in request.headers
        if state["down"]:
            raise httpx.ConnectError("private endpoint and secret", request=request)
        if request.method == "POST":
            assert request.url.path == "/api/v1/chat"
            if state["fail_warm"]:
                return httpx.Response(503)
            state["loaded"] = True
            return httpx.Response(
                200,
                json={
                    "output": [{"type": "message", "content": "OK"}],
                    "model_instance_id": "instance-1",
                },
            )
        if request.url.host == "text.test":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            200,
            json={
                "models": (
                    []
                    if state["missing"]
                    else [
                        {
                            "key": settings.vlm_model_id,
                            "type": "llm",
                            "capabilities": {"vision": True},
                            "loaded_instances": [{"id": "instance-1"}] if state["loaded"] else [],
                        }
                    ]
                )
            },
        )

    monitor = ModelReadiness(
        settings,
        transport=httpx.MockTransport(route),
        allow_warmup=True,
        submit=immediate,
        idle_runner=lambda _, action: action() if idle else None,
    )
    return monitor, MemoryRedis(), state, calls


def vlm(monitor, redis):
    return monitor.checks(redis)[0]


def test_polling_distinguishes_unloaded_loaded_and_unreachable_without_inference():
    monitor, redis, state, calls = harness(warm=False)
    result = vlm(monitor, redis)
    assert result.connected and result.loaded is False and result.phase == "unloaded"
    state["loaded"] = True
    result = vlm(monitor, redis)
    assert result.loaded is True and result.phase == "loaded" and result.status == "healthy"
    state["down"] = True
    assert vlm(monitor, redis).connected is False
    assert all(r.method == "GET" for r in calls)
    assert "private" not in json.dumps([c.model_dump(mode="json") for c in monitor.checks(redis)])


def test_jit_warmup_is_once_not_every_poll_and_only_synthetic_image():
    monitor, redis, state, calls = harness()
    assert vlm(monitor, redis).phase == "warming"
    for _ in range(5):
        result = vlm(monitor, redis)
        assert result.phase == "ready" and result.loaded and result.warmed_at
    posts = [r for r in calls if r.method == "POST"]
    assert len(posts) == 1
    body = json.loads(posts[0].content)
    assert body["max_output_tokens"] == 64 and body["store"] is False
    assert body["integrations"] == [] and "previous_response_id" not in body
    assert body["input"][1]["data_url"].startswith("data:image/png;base64,")
    assert not any("/models/load" in str(r.url) for r in calls)
    assert warm_image().data.startswith(b"\x89PNG")
    assert len(warm_image().data) < 512
    # Unload is detected from discovery; the next idle warm-up JIT-loads it again.
    state["loaded"] = False
    assert vlm(monitor, redis).phase == "warming"
    assert len([r for r in calls if r.method == "POST"]) == 2


def test_llm_check_is_reachability_only_even_with_no_selected_model():
    monitor, redis, _, calls = harness()
    result = monitor.checks(redis)[1]
    assert result.phase == "reachable" and result.connected
    assert "No model selected" in result.message
    assert all(r.method == "GET" for r in calls if r.url.host == "text.test")


def test_warmup_deferred_while_pipeline_is_busy():
    monitor, redis, _, calls = harness(idle=False)
    assert vlm(monitor, redis).phase == "warming"
    assert vlm(monitor, redis).phase == "deferred"
    assert not [r for r in calls if r.method == "POST"]


def test_one_warmup_in_flight_and_failure_retry_is_bounded():
    monitor, redis, state, calls = harness()
    state["fail_warm"] = True
    now = [0.0]
    monitor.clock = lambda: now[0]
    assert vlm(monitor, redis).phase == "warming"
    assert vlm(monitor, redis).phase == "failed"
    for _ in range(3):
        vlm(monitor, redis)
    assert len([r for r in calls if r.method == "POST"]) == 1
    now[0] = monitor.settings.vlm_warmup_retry_seconds + 1
    assert vlm(monitor, redis).phase == "warming"
    assert len([r for r in calls if r.method == "POST"]) == 2


def test_slow_load_keeps_polling_without_scheduling_more_warmups():
    monitor, redis, _, calls = harness()
    future = Future()
    submit = Mock(return_value=future)
    monitor.submit = submit
    for _ in range(4):
        assert vlm(monitor, redis).phase == "warming"
    submit.assert_called_once()
    assert all(r.method == "GET" for r in calls)


def test_missing_model_or_invalid_discovery_does_not_start_inference():
    monitor, redis, state, calls = harness()
    state["missing"] = True
    assert vlm(monitor, redis).phase == "missing"
    assert all(r.method == "GET" for r in calls)
    monitor.transport = httpx.MockTransport(
        lambda _: httpx.Response(200, text='{"models":' + " " * 1048576)
    )
    assert vlm(monitor, redis).status == "unhealthy"


def test_idle_slot_blocks_pipeline_admission_and_releases_lock(database):
    settings = Settings(
        _env_file=None, database_url=SecretStr(os.environ["RECALLCAM_TEST_DATABASE_URL"])
    )

    def inspect():
        assert claim_next(database, Queue(), "during-warm", enabled=True) == "busy"
        return "completed"

    assert idle_model_slot(settings, inspect) == "completed"
    assert claim_next(database, Queue(), "after-warm", enabled=True) == "idle"
