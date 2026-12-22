"""LLM_API_KEYS failover against a local mocked HTTP server, with fake keys only.

No provider is called. Each test starts a throwaway server on 127.0.0.1 that answers per
key with scripted statuses, so the real httpx client, headers and status handling run.
"""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from recallcam_shared.inference.llm import ChatMessage, HttpLLMClient, LLMError, LLMErrorCode
from recallcam_shared.inference.llm_router import (
    NO_KEY_LEFT,
    FailureKind,
    MemoryCooldowns,
    RefusedKeys,
    api_keys,
    failure_of_status,
    policy_for,
    routes_from,
)
from recallcam_shared.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
KEYS = ["fake-key-one-111", "fake-key-two-222", "fake-key-three-333"]
OK = (200, {}, {"model": "test-model", "choices": [{"message": {"content": "ok"}}]})
LIMITED = (429, {"Retry-After": "30"}, {"error": {"code": 429, "message": "Too many"}})
GEMINI_INVALID = [
    {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "API_KEY_INVALID",
                    "domain": "googleapis.com",
                }
            ],
        }
    }
]


class Server:
    """Answers each key with its script; the last step repeats. Records key positions."""

    def __init__(self, scripts):
        self.scripts = {key: list(steps) for key, steps in scripts.items()}
        self.hits: list[int] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - http.server API
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                key = self.headers.get("Authorization", "").removeprefix("Bearer ")
                server.hits.append(KEYS.index(key) + 1 if key in KEYS else 0)
                steps = server.scripts.get(key) or [OK]
                status, headers, body = steps.pop(0) if len(steps) > 1 else steps[0]
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def server():
    servers = []

    def start(scripts):
        servers.append(Server(scripts))
        return servers[-1]

    yield start
    for running in servers:
        running.close()


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def settings(url, keys=KEYS, **changes):
    values = {
        "llm_model_id": "test-model",
        "llm_base_url": url,
        "llm_api_keys": ",".join(keys),
        "llm_max_retries": 2,
        "llm_router_cooldown_seconds": 45,
    }
    return Settings(_env_file=None, **(values | changes))


class Harness:
    """One process: shared cooldowns and refused keys across every client it builds."""

    def __init__(self, config):
        self.config = config
        self.clock = Clock()
        self.cooldowns = MemoryCooldowns(self.clock)
        self.refused = RefusedKeys()

    def ask(self):
        policy = policy_for(self.config, self.cooldowns, wall=self.clock, refused=self.refused)
        with HttpLLMClient(
            self.config,
            policy=policy,
            transport=httpx.HTTPTransport(),  # a real socket; skips health recording
            sleep=self.clock.sleep,
            clock=self.clock,
        ) as client:
            return client.chat([ChatMessage("user", "invented question")])


def test_a_429_moves_to_the_next_key_and_cools_the_first_for_retry_after(server):
    running = server({KEYS[0]: [LIMITED]})
    harness = Harness(settings(running.url))

    assert harness.ask().text == "ok"
    assert running.hits == [1, 2]
    assert harness.cooldowns.until("api-key-1") == harness.clock.now + 30

    harness.ask()  # key #1 is cooling down: no request reaches it
    assert running.hits == [1, 2, 2]


def test_a_429_without_retry_after_uses_the_configured_cooldown(server):
    running = server({KEYS[0]: [(429, {}, {"error": {"message": "slow down"}})]})
    harness = Harness(settings(running.url))

    harness.ask()
    assert harness.cooldowns.until("api-key-1") == harness.clock.now + 45


def test_a_cooled_key_is_used_again_once_its_cooldown_ends(server):
    running = server({KEYS[0]: [LIMITED, OK]})
    harness = Harness(settings(running.url))

    harness.ask()
    harness.clock.now += 29
    harness.ask()
    assert running.hits == [1, 2, 2]
    harness.clock.now += 2  # past Retry-After
    harness.ask()
    assert running.hits == [1, 2, 2, 1]


@pytest.mark.parametrize(
    "refusal",
    [
        (401, {}, {"error": {"message": "unauthorized"}}),
        (403, {}, {"error": {"message": "API key blocked"}}),
        (400, {}, GEMINI_INVALID),
    ],
    ids=["401", "403", "400-invalid-key"],
)
def test_a_refused_key_is_disabled_until_restart(server, refusal):
    running = server({KEYS[0]: [refusal, OK]})
    harness = Harness(settings(running.url))

    assert harness.ask().text == "ok"
    assert running.hits == [1, 2]
    harness.clock.now += 10_000  # no cooldown is involved: time does not bring it back
    harness.ask()  # a new policy and client, same process
    assert running.hits == [1, 2, 2]

    harness.refused.clear()  # what a restart does
    harness.ask()
    assert running.hits == [1, 2, 2, 1]


def test_another_400_is_returned_without_switching_keys(server):
    bad = (400, {}, {"error": {"message": "Invalid JSON payload received."}})
    running = server({KEYS[0]: [bad]})
    harness = Harness(settings(running.url))

    with pytest.raises(LLMError) as raised:
        harness.ask()
    assert raised.value.code == LLMErrorCode.REJECTED
    assert running.hits == [1]


def test_server_errors_retry_on_the_same_key_with_backoff(server):
    unavailable = (503, {}, {"error": {"message": "overloaded"}})
    running = server({KEYS[0]: [unavailable, unavailable, OK]})
    harness = Harness(settings(running.url))
    start = harness.clock.now

    assert harness.ask().text == "ok"
    assert running.hits == [1, 1, 1]
    assert harness.clock.now - start == pytest.approx(0.5 + 1.0)


def test_retries_are_bounded_and_never_move_to_another_key(server):
    running = server({KEYS[0]: [(503, {}, {})]})
    harness = Harness(settings(running.url))

    with pytest.raises(LLMError) as raised:
        harness.ask()
    assert raised.value.code == LLMErrorCode.UNAVAILABLE
    assert running.hits == [1, 1, 1]  # one try and LLM_MAX_RETRIES=2


def test_timeouts_retry_on_the_same_key():
    clock = Clock()
    seen = []

    def handler(request):
        seen.append(request.headers["Authorization"].removeprefix("Bearer "))
        if len(seen) < 3:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json=OK[2])

    config = settings("http://127.0.0.1:9/v1")
    policy = policy_for(config, MemoryCooldowns(clock), wall=clock, refused=RefusedKeys())
    with HttpLLMClient(
        config,
        policy=policy,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock,
    ) as client:
        assert client.chat([ChatMessage("user", "q")]).text == "ok"
    assert seen == [KEYS[0]] * 3


def test_when_every_key_fails_each_is_tried_once_and_the_error_is_explicit(server):
    running = server(
        {
            KEYS[0]: [LIMITED],
            KEYS[1]: [(401, {}, {})],
            KEYS[2]: [(429, {"Retry-After": "5"}, {})],
        }
    )
    harness = Harness(settings(running.url))

    with pytest.raises(LLMError) as raised:
        harness.ask()
    assert running.hits == [1, 2, 3]
    assert raised.value.code == LLMErrorCode.RATE_LIMITED
    assert str(raised.value) == NO_KEY_LEFT

    with pytest.raises(LLMError) as again:  # nothing eligible: no request is sent
        harness.ask()
    assert running.hits == [1, 2, 3]
    assert str(again.value) == NO_KEY_LEFT


def test_every_key_refused_reports_an_authentication_error(server):
    running = server({key: [(403, {}, {})] for key in KEYS})
    harness = Harness(settings(running.url))

    with pytest.raises(LLMError) as raised:
        harness.ask()
    assert running.hits == [1, 2, 3]
    assert raised.value.code == LLMErrorCode.AUTHENTICATION
    assert str(raised.value) == NO_KEY_LEFT


def test_without_llm_api_keys_the_single_llm_api_key_works_as_before(server):
    running = server({KEYS[0]: [OK]})
    config = settings(running.url, keys=[], llm_api_key=KEYS[0])

    [route] = routes_from(config)
    assert (route.name, route.project) == ("route-1", "local")
    assert not policy_for(config).keys_mode
    Harness(config).ask()
    assert running.hits == [1]


def test_one_key_in_llm_api_keys_and_parsing():
    config = settings("http://127.0.0.1:1234/v1", keys=[" a ", "", "b", "a", " "])
    assert [k.get_secret_value() for k in api_keys(config)] == ["a", "b"]
    assert [r.name for r in routes_from(config)] == ["key #1", "key #2"]

    single = routes_from(settings("http://127.0.0.1:1234/v1", keys=["only"]))
    assert [(r.name, r.project) for r in single] == [("key #1", "api-key-1")]


def test_llm_api_keys_to_an_external_provider_need_team_approval():
    url = "https://generativelanguage.googleapis.com/v1beta/openai"
    with pytest.raises(LLMError, match="LLM_EXTERNAL_PROVIDER_APPROVED"):
        routes_from(settings(url))
    assert len(routes_from(settings(url, llm_external_provider_approved=True))) == 3


def test_the_router_routes_win_over_llm_api_keys():
    config = settings(
        "https://example.test/v1",
        llm_router_enabled=True,
        llm_external_provider_approved=True,
        llm_route_1_project="team-project",
        llm_route_1_api_key="route-key",
    )
    assert [r.name for r in routes_from(config)] == ["route-1"]
    assert not policy_for(config, MemoryCooldowns()).keys_mode


def test_only_an_explicit_invalid_key_400_counts_as_a_refused_key():
    assert failure_of_status(400, {}, GEMINI_INVALID).kind == FailureKind.CREDENTIAL
    assert failure_of_status(400, {}, json.dumps(GEMINI_INVALID)).kind == FailureKind.CREDENTIAL
    openai = {"error": {"code": "invalid_api_key", "message": "Incorrect API key provided"}}
    assert failure_of_status(400, {}, openai).kind == FailureKind.CREDENTIAL
    for body in (
        {"error": {"message": "Invalid JSON payload received."}},
        {"error": {"message": "model not found"}},
        None,
        b"not json",
    ):
        assert failure_of_status(400, {}, body).kind == FailureKind.FATAL


def test_no_key_appears_in_logs_errors_or_reprs(server, caplog):
    running = server(
        {
            KEYS[0]: [LIMITED],
            KEYS[1]: [(400, {}, GEMINI_INVALID)],
            KEYS[2]: [(401, {}, {"error": {"message": f"bad key {KEYS[2]}"}})],
        }
    )
    harness = Harness(settings(running.url))
    caplog.set_level(logging.DEBUG)

    with pytest.raises(LLMError) as raised:
        harness.ask()
    exposed = "\n".join(
        [
            caplog.text,
            str(raised.value),
            repr(raised.value),
            repr(routes_from(harness.config)),
            repr(harness.config),
            str(harness.config.model_dump()),
        ]
    )
    for key in KEYS:
        assert key not in exposed
    assert "key #1" in caplog.text and "key #2" in caplog.text


def test_env_example_carries_an_empty_llm_api_keys():
    example = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "LLM_API_KEYS=" in example
    assert not api_keys(Settings(_env_file=ROOT / ".env.example"))
