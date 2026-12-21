"""Fixture-only checks for event-driven model health. Never contacts a provider."""

import json
from contextlib import contextmanager

import httpx
import pytest

from recallcam_shared import model_observations as observations
from recallcam_shared import model_probes as probes
from recallcam_shared.settings import Settings


class StoredRedis:
    def __init__(self):
        self.values = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def get(self, key):
        return self.values.get(key)

    def eval(self, script, count, key, value, order):
        old = json.loads(self.values[key]) if key in self.values else None
        if old is None or old["order"] <= order:
            self.values[key] = value


@pytest.fixture
def cache(monkeypatch):
    store = StoredRedis()
    monkeypatch.setattr(observations, "_local", {})
    monkeypatch.setattr(observations, "redis_client", lambda _: store)
    return store


def configured():
    return Settings(
        _env_file=None,
        llm_router_enabled=False,
        llm_model_id="fixture-text",
        llm_base_url="http://text.invalid/v1",
        llm_api_key="fake-test-secret",
        vlm_base_url="http://vision.invalid",
        vlm_model_id="fixture-vision",
        vlm_api_style="lmstudio-native",
    )


def test_observation_recovers_and_config_change_becomes_unknown(cache):
    settings = configured()
    assert observations.read_observation(settings, "llm")["phase"] == "unknown"
    observations.observe(settings, "llm", False, error_code="TIMEOUT")
    assert observations.read_observation(settings, "llm")["connected"] is False
    observations.observe(settings, "llm", True)
    first = observations.read_observation(settings, "llm")
    assert first["connected"] is True and first["source"] == "request"
    assert observations.read_observation(settings, "llm")["checked_at"] == first["checked_at"]
    changed = settings.model_copy(update={"llm_model_id": "different-fixture"})
    assert observations.read_observation(changed, "llm")["phase"] == "unknown"
    raw = json.dumps(cache.values)
    assert "fake-test-secret" not in raw and "text.invalid" not in raw


@pytest.mark.parametrize("name", ["llm", "vlm"])
def test_explicit_probe_is_tiny_and_stateless(monkeypatch, cache, name):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert body.get("max_tokens", body.get("max_output_tokens")) == 8
        assert "tools" not in body and "system_prompt" not in body
        if name == "llm":
            assert body["messages"] == [{"role": "user", "content": "Reply OK."}]
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})
        assert body["input"] == "Reply OK." and body["store"] is False
        return httpx.Response(200, json={"output": [{"type": "message", "content": "OK"}]})

    original_client = httpx.Client
    monkeypatch.setattr(
        probes.httpx,
        "Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )

    @contextmanager
    def slot(*_):
        yield True

    monkeypatch.setattr(probes, "_slot", slot)
    result = probes.check_model(configured(), name)
    assert len(calls) == 1 and result["connected"] is True and result["source"] == "manual"


def test_normal_mock_adapter_does_not_publish_fake_health(monkeypatch, cache):
    from recallcam_shared.inference.llm import ChatMessage, HttpLLMClient

    handler = httpx.MockTransport(
        lambda _: httpx.Response(
            200, json={"choices": [{"message": {"content": "fixture"}, "finish_reason": "stop"}]}
        )
    )
    with HttpLLMClient(configured(), transport=handler) as client:
        client.chat([ChatMessage("user", "fixture")])
    assert observations.read_observation(configured(), "llm")["checked_at"] is None
