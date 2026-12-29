"""Mocked image HTTP requests. These are not real model quality or speed measurements."""

import json
from unittest.mock import Mock

import httpx
import pytest

from recallcam_shared.inference.vlm import HttpVLMClient, VLMError, VLMErrorCode, VLMImage
from recallcam_shared.settings import Settings

IMAGE = VLMImage(b"\xff\xd8\xffsynthetic")


def native(text='{"text":"A person stands.","supporting_event_ids":[]}', **kw):
    return httpx.Response(200, json={"output": [{"type": "message", "content": text}], **kw})


def client(*steps, **overrides):
    requests = []
    steps = iter(steps)

    def handler(request):
        requests.append(request)
        step = next(steps)
        if isinstance(step, Exception):
            raise step
        return step

    config = {
        "vlm_model_id": "gemini-3.5-flash-lite",
        "vlm_base_url": "http://localhost:1234",
        "vlm_api_style": "lmstudio-native",
        "vlm_max_retries": 0,
        "vlm_max_output_tokens": 512,
    } | overrides
    config["llm_base_url"] = config["vlm_base_url"]
    return (
        HttpVLMClient(Settings(_env_file=None, **config), transport=httpx.MockTransport(handler)),
        requests,
    )


def describe(model, images=(IMAGE,)):
    return model.describe(system="factual instruction", prompt="selected evidence", images=images)


def test_native_multi_image_stateless_payload_and_metrics():
    model, requests = client(
        native(
            stats={
                "tokens_per_second": 21.5,
                "time_to_first_token_seconds": 1.2,
                "total_output_tokens": 32,
            },
            model_instance_id="instance",
        ),
        llm_api_key="private-key",
    )
    with model:
        reply = describe(model, (IMAGE, IMAGE))
    request = requests[0]
    assert str(request.url) == "http://localhost:1234/api/v1/chat"
    body = json.loads(request.content)
    assert body["model"] == "gemini-3.5-flash-lite"
    assert body["store"] is False and body["integrations"] == []
    assert "previous_response_id" not in body
    assert body["stream"] is False and body["max_output_tokens"] == 512
    assert [v["type"] for v in body["input"]] == ["text", "image", "image"]
    assert body["input"][1]["data_url"].startswith("data:image/jpeg;base64,")
    assert request.headers["authorization"] == "Bearer private-key"
    assert reply.tokens_per_second == 21.5 and reply.time_to_first_token_seconds == 1.2
    assert reply.output_tokens == 32 and reply.instance_id == "instance"


def test_openai_compatible_wire_format():
    response = httpx.Response(
        200, json={"choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}]}
    )
    model, requests = client(
        response,
        vlm_api_style="openai-compatible",
        vlm_base_url="http://localhost:1234/v1",
        llm_api_key="",
    )
    with model:
        assert describe(model).text == "answer"
    body = json.loads(requests[0].content)
    assert str(requests[0].url).endswith("/v1/chat/completions")
    assert "authorization" not in requests[0].headers
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][1]["content"][1]["type"] == "image_url"


@pytest.mark.parametrize(
    "base",
    [
        "https://vision.example.test/v1",
        "https://vision.example.test/custom/api",
        "https://vision.example.test",
    ],
)
def test_openai_compatible_arbitrary_base_url(base):
    response = httpx.Response(
        200, json={"choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}]}
    )
    model, requests = client(
        response,
        vlm_api_style="openai-compatible",
        vlm_base_url=base,
        vlm_model_id="configured-vision-model",
        llm_api_key="private-key",
    )
    with model:
        assert describe(model).text == "answer"
    assert str(requests[0].url) == base + "/chat/completions"
    assert json.loads(requests[0].content)["model"] == "configured-vision-model"
    assert requests[0].headers["authorization"] == "Bearer private-key"


def test_per_call_budget_is_capped_and_does_not_mutate_client_defaults():
    model, requests = client(native(), native(), vlm_timeout_seconds=20)
    with model:
        model.describe(system="factual", prompt="evidence", images=[IMAGE], timeout_seconds=2)
        describe(model)
    assert 0 < requests[0].extensions["timeout"]["read"] <= 2
    assert 2 < requests[1].extensions["timeout"]["read"] <= 20


@pytest.mark.parametrize("budget", [True, 0, -1, float("nan"), float("inf"), "5"])
def test_invalid_per_call_budget_sends_no_request(budget):
    model, requests = client(native())
    with model, pytest.raises(VLMError) as error:
        model.describe(system="factual", prompt="evidence", images=[IMAGE], timeout_seconds=budget)
    assert error.value.code == VLMErrorCode.INVALID_INPUT and requests == []


def test_query_budget_prevents_retry_backoff_and_rejects_late_reply():
    model, requests = client(httpx.Response(503), vlm_max_retries=2)
    model._sleep = Mock()
    with model, pytest.raises(VLMError):
        model.describe(system="factual", prompt="evidence", images=[IMAGE], timeout_seconds=0.1)
    assert len(requests) == 1
    model._sleep.assert_not_called()
    model, _ = client(native())
    ticks = iter((0, 0, 2))
    model._clock = lambda: next(ticks)
    with model, pytest.raises(VLMError) as error:
        model.describe(system="factual", prompt="evidence", images=[IMAGE], timeout_seconds=1)
    assert error.value.code == VLMErrorCode.TIMEOUT


@pytest.mark.parametrize(
    "status,code,attempts",
    [
        (401, "AUTHENTICATION", 1),
        (403, "AUTHENTICATION", 1),
        (400, "REJECTED", 1),
        (429, "UNAVAILABLE", 3),
        (503, "UNAVAILABLE", 3),
        (302, "REJECTED", 1),
    ],
)
def test_classified_failures_retries_and_safe_messages(status, code, attempts):
    model, requests = client(
        *(httpx.Response(status, text="private-response-key") for _ in range(3)), vlm_max_retries=2
    )
    model._sleep = Mock()
    with model, pytest.raises(VLMError) as error:
        describe(model)
    assert error.value.code == code and len(requests) == attempts
    assert "private" not in str(error.value)


def test_retry_can_recover_and_deadline_is_checked_after_a_call():
    model, requests = client(httpx.Response(503), native(), vlm_max_retries=1)
    model._sleep = Mock()
    with model:
        assert describe(model).text
    assert len(requests) == 2
    model, requests = client(native(), vlm_timeout_seconds=1)
    ticks = iter((0, 0, 2))
    model._clock = lambda: next(ticks)
    with model, pytest.raises(VLMError) as error:
        describe(model)
    assert error.value.code == VLMErrorCode.TIMEOUT


@pytest.mark.parametrize(
    "error,code",
    [(httpx.ReadTimeout("private"), "TIMEOUT"), (httpx.ConnectError("private"), "UNAVAILABLE")],
)
def test_transport_errors_are_safe(error, code):
    model, _ = client(error)
    with model, pytest.raises(VLMError) as caught:
        describe(model)
    assert caught.value.code == code
    assert "private" not in str(caught.value)


@pytest.mark.parametrize(
    "images",
    [(), (VLMImage(b"not jpeg"),), (VLMImage(b"\xff\xd8\xff" + b"0" * 2048),), (IMAGE,) * 9],
)
def test_invalid_inputs_never_make_a_request(images):
    model, requests = client(vlm_max_image_bytes=1024)
    with model, pytest.raises(VLMError) as error:
        describe(model, images)
    assert error.value.code == VLMErrorCode.INVALID_INPUT and not requests


@pytest.mark.parametrize(
    "body",
    [
        {"output": []},
        {"output": [{"type": "tool_call"}]},
        {"output": [{"type": "message", "content": "<think>unfinished"}]},
        {"output": [{"type": "message", "content": []}]},
    ],
)
def test_invalid_or_tool_responses_fail(body):
    model, _ = client(httpx.Response(200, json=body))
    with model, pytest.raises(VLMError) as error:
        describe(model)
    assert error.value.code == VLMErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    "style,url",
    [
        ("lmstudio-native", "http://localhost:1234/api/v1/chat"),
        ("openai-compatible", "http://localhost:1234/v1/chat/completions"),
        ("openai-compatible", "http://localhost:1234/v1?key=private"),
    ],
)
def test_invalid_base_urls_fail_before_request(style, url):
    with pytest.raises(VLMError) as error:
        client(vlm_api_style=style, vlm_base_url=url)
    assert error.value.code == VLMErrorCode.NOT_CONFIGURED


def test_provider_reported_model_is_preserved():
    model, _ = client(native(model="another-model"))
    with model:
        assert describe(model).model == "another-model"


def test_openai_truncation_is_not_success():
    body = {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]}
    model, _ = client(
        httpx.Response(200, json=body),
        vlm_api_style="openai-compatible",
        vlm_base_url="http://localhost:1234/v1",
    )
    with model, pytest.raises(VLMError) as error:
        describe(model)
    assert error.value.code == VLMErrorCode.INVALID_RESPONSE


def routed_settings(**overrides):
    config = dict(
        llm_router_enabled=True,
        llm_router_max_switches=4,
        llm_external_provider_approved=True,
        llm_model_id="vision",
        vlm_model_id="vision",
        llm_base_url="https://provider.test/v1",
        vlm_base_url="https://provider.test/v1",
        vlm_api_style="openai-compatible",
        vlm_max_retries=0,
    )
    for i, project in enumerate(("a", "a", "b", "b", "c"), 1):
        config[f"llm_route_{i}_project"] = project
        config[f"llm_route_{i}_api_key"] = f"secret-{i}"
    return Settings(_env_file=None, **(config | overrides))


def test_vision_and_text_share_project_cooldowns_and_payload_survives_failover():
    from recallcam_shared.inference.llm_router import MemoryCooldowns, policy_for

    settings = routed_settings()
    shared = MemoryCooldowns()
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
        )

    with HttpVLMClient(settings, transport=httpx.MockTransport(respond), cooldowns=shared) as model:
        assert describe(model).text == "ok"
        assert describe(model).text == "ok"
    assert [r.headers["authorization"] for r in calls] == [
        "Bearer secret-1",
        "Bearer secret-3",
        "Bearer secret-5",
        "Bearer secret-5",
    ]
    assert len({r.content for r in calls}) == 1
    assert policy_for(settings, shared).eligible(set()).name == "route-5"


def test_vision_excludes_other_destinations_models_and_cooling_projects():
    from recallcam_shared.inference.llm_router import FailureKind, MemoryCooldowns

    shared = MemoryCooldowns()
    shared.block("a", 10**10, FailureKind.RATE_LIMIT)
    settings = routed_settings(
        llm_route_3_base_url="https://other.test", llm_route_4_model_id="text"
    )
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(429, json={"error": {"message": "private"}})

    with HttpVLMClient(settings, transport=httpx.MockTransport(respond), cooldowns=shared) as model:
        for _ in range(2):
            with pytest.raises(VLMError) as exc:
                describe(model)
            assert exc.value.code == VLMErrorCode.UNAVAILABLE
            assert "private" not in str(exc.value)
    assert len(calls) == 1 and calls[0].headers["authorization"] == "Bearer secret-5"


@pytest.mark.parametrize(
    "override",
    [
        {"llm_external_provider_approved": False},
        {"vlm_model_id": "unmatched"},
        {"vlm_base_url": "https://other.test"},
    ],
)
def test_vision_fails_closed_without_approved_matching_route(override):
    with pytest.raises(VLMError) as exc:
        HttpVLMClient(routed_settings(**override))
    assert exc.value.code == VLMErrorCode.NOT_CONFIGURED
