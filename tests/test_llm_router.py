"""R08 LLM router: one policy for the HTTP client and the SDK answering agent.

Mocked provider responses and scripted SDK models only: no request reaches Google and no
real key is needed. The error bodies follow Google's documented google.rpc.Status shape
(QuotaFailure, RetryInfo); real Gemini behaviour still needs a check with a real key.
"""

import asyncio
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import openai
import pytest
from agents.models.interface import Model
from chat_model import chat_model
from pydantic import SecretStr
from test_answer_agent import PLAN, QUERY_ID, RANKED, FakeLLM, FixtureSearch, search
from test_answer_streaming import FIRST, SECOND, Recorder

from recallcam_backend.query.agent import AgentLimits, AnswerAgent
from recallcam_backend.query.answer_model import (
    AnswerModelUnavailable,
    RoutedChatModel,
    answer_model,
)
from recallcam_shared.contracts.answer import AnswerFailure, AnswerStatus
from recallcam_shared.inference.llm import ChatMessage, HttpLLMClient, LLMError, LLMErrorCode
from recallcam_shared.inference.llm_router import (
    FailureKind,
    MemoryCooldowns,
    RedisCooldowns,
    Route,
    RoutePolicy,
    RouterLimits,
    failure_of_status,
    next_quota_day,
    project_key,
    routes_from,
)
from recallcam_shared.settings import Settings

KEYS = {f"route-{i}": f"AIza-fake-key-{i}" for i in range(1, 6)}
URL = "https://llm.example.test/v1"


def rate_limit(quota="GenerateRequestsPerMinutePerProjectPerModel-FreeTier", delay="7s"):
    """A Gemini 429 body as documented (google.rpc.QuotaFailure and RetryInfo)."""
    details = [
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaMetric": "generate_requests", "quotaId": quota}],
        }
    ]
    if delay:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
    return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": details}}


DAILY = rate_limit("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "34s")
OK = {"model": "gemini-x", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}


def route(n, project):
    return Route(f"route-{n}", project, URL, "gemini-x", SecretStr(KEYS[f"route-{n}"]))


class Clock:
    """Monotonic and wall clocks that only move when the code sleeps."""

    def __init__(self):
        self.now = 1_000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def policy(routes, clock, *, retries=1, switches=2, cooldown=60.0, cooldowns=None):
    return RoutePolicy(
        routes,
        cooldowns or MemoryCooldowns(clock),
        RouterLimits(max_retries=retries, max_switches=switches, default_cooldown=cooldown),
        wall=clock,
    )


def client(routes_policy, clock, replies, seen):
    """HttpLLMClient over a mock provider: `replies[route]` is a list of (status, body)."""

    def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        name = next(n for n, k in KEYS.items() if k == key)
        seen.append(name)
        status, body = replies[name].pop(0) if len(replies[name]) > 1 else replies[name][0]
        return httpx.Response(status, json=body)

    settings = Settings(_env_file=None, llm_model_id="gemini-x", llm_timeout_seconds=30)
    return HttpLLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock,
        policy=routes_policy,
    )


def ask(llm):
    return llm.chat([ChatMessage("user", "q")])


# --- Reading the provider's errors ---------------------------------------------------


def test_429_details_separate_short_limits_from_spent_daily_quotas():
    minute = failure_of_status(429, {}, rate_limit())
    assert minute.kind == FailureKind.RATE_LIMIT and minute.retry_after == 7
    daily = failure_of_status(429, {}, DAILY)
    assert daily.kind == FailureKind.DAILY_QUOTA  # the short retryDelay is not trusted
    wrapped = failure_of_status(429, {}, [DAILY])  # list form of the compatible endpoint
    assert wrapped.kind == FailureKind.DAILY_QUOTA
    bare = failure_of_status(429, {}, b"not json")
    assert bare.kind == FailureKind.RATE_LIMIT and bare.retry_after is None


def test_retry_after_header_wins_in_seconds_or_as_a_date():
    assert failure_of_status(429, {"retry-after": "12"}, rate_limit()).retry_after == 12
    now = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)
    dated = failure_of_status(429, {"retry-after": "Sun, 20 Dec 2026 10:00:30 GMT"}, None, now=now)
    assert dated.retry_after == 30


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, FailureKind.CREDENTIAL),
        (403, FailureKind.CREDENTIAL),
        (400, FailureKind.FATAL),
        (404, FailureKind.FATAL),
        (500, FailureKind.TRANSIENT),
        (503, FailureKind.TRANSIENT),
    ],
)
def test_other_statuses(status, kind):
    assert failure_of_status(status).kind == kind


def test_daily_quotas_reset_at_midnight_pacific_time():
    winter = next_quota_day(
        datetime(2026, 12, 20, 9, 0, tzinfo=UTC), "America/Los_Angeles"
    )  # 01:00 in California
    assert winter == datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    summer = next_quota_day(datetime(2026, 7, 1, 20, 0, tzinfo=UTC), "America/Los_Angeles")
    assert summer == datetime(2026, 7, 2, 7, 0, tzinfo=UTC)


# --- Configuration -------------------------------------------------------------------


def test_router_off_keeps_the_single_local_server():
    routes = routes_from(
        Settings(_env_file=None, llm_model_id="local", llm_base_url="http://127.0.0.1:1234/v1/")
    )
    assert [(r.name, r.base_url, r.model_id) for r in routes] == [
        ("route-1", "http://127.0.0.1:1234/v1", "local")
    ]


def gemini(**changes):
    values = dict(
        llm_router_enabled=True,
        llm_base_url=URL,
        llm_quota_timezone="America/Los_Angeles",
        llm_external_provider_approved=True,
        llm_model_id="gemini-x",
        llm_route_1_project="team-a",
        llm_route_1_api_key=SecretStr(KEYS["route-1"]),
        llm_route_3_project="team-b",
        llm_route_3_api_key=SecretStr(KEYS["route-3"]),
        llm_route_3_model_id="gemini-y",
    )
    return Settings(_env_file=None, **(values | changes))


def test_router_reads_up_to_five_routes_with_their_projects():
    routes = routes_from(gemini())
    assert [(r.name, r.project, r.model_id) for r in routes] == [
        ("route-1", "team-a", "gemini-x"),
        ("route-3", "team-b", "gemini-y"),
    ]
    assert routes[0].base_url == URL
    assert KEYS["route-1"] not in repr(routes)  # keys never appear in logs or traces


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        (dict(llm_external_provider_approved=False), "LLM_EXTERNAL_PROVIDER_APPROVED"),
        (dict(llm_route_1_project=""), "LLM_ROUTE_1_PROJECT"),
        (dict(llm_route_3_api_key=SecretStr("")), "LLM_ROUTE_3_API_KEY"),
        (dict(llm_model_id="", llm_route_3_model_id=""), "LLM_MODEL_ID"),
    ],
)
def test_incomplete_or_unapproved_routes_are_refused(changes, words):
    with pytest.raises(LLMError) as caught:
        routes_from(gemini(**changes))
    assert caught.value.code == LLMErrorCode.NOT_CONFIGURED and words in str(caught.value)
    with pytest.raises(AnswerModelUnavailable):
        answer_model(gemini(**changes))


def test_the_documented_example_loads_with_the_router_off():
    example = Path(__file__).resolve().parents[1] / ".env.example"
    if not example.exists():
        pytest.skip(".env.example is not in this image")
    settings = Settings(_env_file=example)
    assert not settings.llm_router_enabled and settings.llm_route_1_base_url is None
    assert not settings.llm_external_provider_approved


def test_a_private_server_needs_no_external_approval():
    settings = gemini(
        llm_external_provider_approved=False,
        llm_route_1_base_url="http://192.168.1.20:8000/v1",
        llm_route_3_base_url="http://localhost:8001/v1",
    )
    assert len(routes_from(settings)) == 2


# --- HTTP client ---------------------------------------------------------------------


def test_success_uses_the_first_route():
    clock, seen = Clock(), []
    llm = client(
        policy([route(1, "a"), route(2, "b")], clock), clock, {"route-1": [(200, OK)]}, seen
    )
    assert ask(llm).text == "ok" and seen == ["route-1"]


def test_a_rate_limit_cools_the_whole_project_and_moves_to_another_one():
    clock, seen = Clock(), []
    routes = [route(1, "a"), route(2, "a"), route(3, "b")]  # two keys share project a
    shared = policy(routes, clock)
    llm = client(shared, clock, {"route-1": [(429, rate_limit())], "route-3": [(200, OK)]}, seen)
    assert ask(llm).text == "ok"
    assert seen == ["route-1", "route-3"]  # route-2 is skipped: same quota as route-1
    assert clock.slept == []  # moved at once, without waiting
    assert shared.cooldowns.until("a") == clock.now + 7  # from RetryInfo
    seen.clear()
    assert ask(llm).text == "ok" and seen == ["route-3"]  # the next call starts elsewhere


def test_a_short_limit_on_the_only_project_waits_once_within_the_budget():
    clock, seen = Clock(), []
    llm = client(
        policy([route(1, "a")], clock), clock, {"route-1": [(429, rate_limit()), (200, OK)]}, seen
    )
    assert ask(llm).text == "ok" and seen == ["route-1", "route-1"] and clock.slept == [7]


def test_a_limit_longer_than_the_budget_fails_at_once():
    clock, seen = Clock(), []
    llm = client(
        policy([route(1, "a")], clock), clock, {"route-1": [(429, rate_limit(delay="600s"))]}, seen
    )
    with pytest.raises(LLMError) as caught:
        ask(llm)
    assert caught.value.code == LLMErrorCode.RATE_LIMITED and seen == ["route-1"]
    assert clock.slept == []


def test_spent_daily_quotas_are_never_retried_and_the_call_stops():
    clock, seen = Clock(), []
    shared = policy([route(1, "a"), route(2, "b")], clock)
    llm = client(shared, clock, {"route-1": [(429, DAILY)], "route-2": [(429, DAILY)]}, seen)
    with pytest.raises(LLMError) as caught:
        ask(llm)
    assert caught.value.code == LLMErrorCode.RATE_LIMITED
    assert seen == ["route-1", "route-2"] and clock.slept == []
    reset = next_quota_day(
        datetime.fromtimestamp(clock.now, UTC), shared.quota_timezone
    ).timestamp()
    assert shared.cooldowns.until("a") == reset
    seen.clear()
    with pytest.raises(LLMError):  # nothing eligible: no request is even sent
        ask(llm)
    assert seen == []


def test_switches_are_bounded_instead_of_cycling_through_every_key():
    clock, seen = Clock(), []
    routes = [route(n, f"p{n}") for n in range(1, 6)]
    replies = {name: [(429, rate_limit(delay="600s"))] for name in KEYS}
    llm = client(policy(routes, clock, switches=2), clock, replies, seen)
    with pytest.raises(LLMError) as caught:
        ask(llm)
    assert caught.value.code == LLMErrorCode.RATE_LIMITED and seen == [
        "route-1",
        "route-2",
        "route-3",
    ]


def test_a_refused_key_moves_to_another_key_even_in_the_same_project():
    clock, seen = Clock(), []
    shared = policy([route(1, "a"), route(2, "a")], clock)
    llm = client(shared, clock, {"route-1": [(401, {})], "route-2": [(200, OK)]}, seen)
    assert ask(llm).text == "ok" and seen == ["route-1", "route-2"]
    assert shared.cooldowns.until("a") is None  # a bad key is not a quota


def test_a_bad_request_is_not_retried_anywhere():
    clock, seen = Clock(), []
    llm = client(
        policy([route(1, "a"), route(2, "b")], clock), clock, {"route-1": [(400, {})]}, seen
    )
    with pytest.raises(LLMError) as caught:
        ask(llm)
    assert caught.value.code == LLMErrorCode.REJECTED and seen == ["route-1"]


def test_timeouts_retry_with_backoff_then_move_within_the_deadline():
    clock, seen = Clock(), []

    def handler(request):
        name = next(n for n, k in KEYS.items() if request.headers["authorization"].endswith(k))
        seen.append(name)
        if name == "route-1":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json=OK)

    settings = Settings(_env_file=None, llm_model_id="gemini-x", llm_timeout_seconds=30)
    llm = HttpLLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock,
        policy=policy([route(1, "a"), route(2, "b")], clock, retries=1),
    )
    assert ask(llm).text == "ok"
    assert seen == ["route-1", "route-1", "route-2"] and clock.slept == [0.5]


def test_errors_and_logs_never_show_keys_projects_or_bodies(caplog):
    caplog.set_level(logging.DEBUG)
    clock, seen = Clock(), []
    body = rate_limit() | {"secret": "prompt text"}
    llm = client(
        policy([route(1, "project-alpha")], clock, retries=0),
        clock,
        {"route-1": [(429, body)]},
        seen,
    )
    with pytest.raises(LLMError) as caught:
        ask(llm)
    shown = str(caught.value) + caplog.text
    for secret in (KEYS["route-1"], "project-alpha", "prompt text"):
        assert secret not in shown
    assert "route-1" in caplog.text


def test_concurrent_calls_share_one_cooldown():
    clock = Clock()
    lock, seen = threading.Lock(), []
    limited = threading.Event()

    def handler(request):
        name = next(n for n, k in KEYS.items() if request.headers["authorization"].endswith(k))
        with lock:
            seen.append(name)
        if name == "route-1" and not limited.is_set():
            limited.set()
            return httpx.Response(429, json=rate_limit(delay="300s"))
        return httpx.Response(200, json=OK)

    shared = policy([route(1, "a"), route(2, "b")], clock, retries=0)
    settings = Settings(_env_file=None, llm_model_id="gemini-x")
    llm = HttpLLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock,
        policy=shared,
    )
    ask(llm)  # one call meets the limit and blocks project a for everyone
    results = []
    threads = [threading.Thread(target=lambda: results.append(ask(llm).text)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert results == ["ok"] * 8
    assert seen.count("route-1") == 1  # no thread retried the cooled-down project


# --- Shared cooldowns ----------------------------------------------------------------


class FakeRedis:
    """In-memory Redis: `eval` plays the router's script as one atomic step."""

    def __init__(self, broken=False):
        self.data, self.ttl, self.broken = {}, {}, broken
        self.evals = 0

    def get(self, key):
        if self.broken:
            raise ConnectionError("redis://:password@host down")
        return self.data.get(key)

    def set(self, key, value, px):
        raise AssertionError("block() must not write outside its atomic script")

    def eval(self, script, numkeys, key, value, until, ttl_ms):
        if self.broken:
            raise ConnectionError("down")
        assert numkeys == 1 and "redis.call('SET'" in script
        self.evals += 1
        current = self.data.get(key)
        if current is None or json.loads(current)["until"] < float(until):
            self.data[key], self.ttl[key] = value, ttl_ms


def test_redis_shares_cooldowns_between_processes_without_credentials():
    clock, redis = Clock(), FakeRedis()
    backend, worker = RedisCooldowns(redis, clock), RedisCooldowns(redis, clock)
    backend.block("team-a", clock.now + 30, FailureKind.RATE_LIMIT)
    assert worker.until("team-a") == clock.now + 30  # another process sees it
    stored = json.dumps(redis.data)
    assert project_key("team-a") in stored and "team-a" not in stored
    assert not any(key in stored for key in KEYS.values())
    backend.block("team-a", clock.now + 5, FailureKind.RATE_LIMIT)  # an earlier end never wins
    assert worker.until("team-a") == clock.now + 30
    clock.now += 31
    assert worker.until("team-a") is None


def test_redis_block_is_one_atomic_operation():
    clock, redis = Clock(), FakeRedis()
    redis.get = lambda key: pytest.fail("block() must not read before it writes")
    RedisCooldowns(redis, clock).block("a", clock.now + 30, FailureKind.RATE_LIMIT)
    assert redis.evals == 1


def test_real_redis_concurrent_blocks_keep_the_latest_end_and_its_ttl():
    """Many processes block one project at once: the latest end and its TTL survive."""
    from redis import Redis

    url = os.environ.get("RECALLCAM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RECALLCAM_TEST_REDIS_URL to a disposable Redis instance.")
    project = f"test-{uuid4()}"
    key = RedisCooldowns.PREFIX + project_key(project)
    now = time.time()
    ends = [now + seconds for seconds in range(5, 85, 5)]  # 16 writers, 5 s to 80 s
    with Redis.from_url(url, socket_timeout=2) as redis:
        try:
            for _ in range(5):  # repeat to vary the interleaving
                redis.delete(key)
                start = threading.Barrier(len(ends))

                def write(end, start):
                    start.wait()
                    RedisCooldowns(redis).block(project, end, FailureKind.RATE_LIMIT)

                threads = [threading.Thread(target=write, args=(end, start)) for end in ends]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                assert json.loads(redis.get(key))["until"] == max(ends)
                assert redis.pttl(key) > 70_000  # the longest TTL, never a shorter one
            RedisCooldowns(redis).block(project, now + 5, FailureKind.RATE_LIMIT)
            assert redis.pttl(key) > 70_000  # an earlier end changes nothing
            assert RedisCooldowns(redis).until(project) == max(ends)
        finally:
            redis.delete(key)


def test_redis_failure_falls_back_to_this_process(caplog):
    clock = Clock()
    cooldowns = RedisCooldowns(FakeRedis(broken=True), clock)
    cooldowns.block("a", clock.now + 10, FailureKind.RATE_LIMIT)
    assert cooldowns.until("a") == clock.now + 10
    assert "password" not in caplog.text and caplog.text.count("not shared") == 1


# --- SDK answering agent -------------------------------------------------------------


def sdk_error(status, body):
    request = httpx.Request("POST", URL + "/chat/completions")
    response = httpx.Response(status, json=body, request=request)
    kind = openai.RateLimitError if status == 429 else openai.APIStatusError
    return kind("provider error", response=response, body=body)


class Failing(Model):
    """Wraps a scripted SDK model; raises `errors[n]` on call n (None means delegate)."""

    def __init__(self, inner, errors, after_first_event=False):
        self.inner, self.errors, self.after = inner, list(errors), after_first_event
        self.model, self.calls = "gemini-x", 0

    async def get_response(self, *args, **kwargs):
        raise NotImplementedError

    async def stream_response(self, *args, **kwargs):
        error = self.errors[self.calls] if self.calls < len(self.errors) else None
        self.calls += 1
        if error is not None and not self.after:
            raise error
        sent = False
        async for event in self.inner.stream_response(*args, **kwargs):
            yield event
            sent = True
            if error is not None and sent:
                raise error


def routed(models, routes, **options):
    clock = Clock()
    return RoutedChatModel(
        policy(routes, clock, **options),
        budget_seconds=30,
        models=models,
        clock=clock,
        sleep=lambda s: asyncio.sleep(0),
    )


def run_agent(model, tools=()):
    recorder = Recorder()
    agent = AnswerAgent(model, limits=AgentLimits(), clock=lambda: 0.0)
    return agent.answer(QUERY_ID, PLAN, tools, RANKED, events=recorder), recorder


def test_sdk_moves_to_another_project_before_anything_streamed():
    first = Failing(chat_model(FakeLLM(FIRST + SECOND)), [sdk_error(429, rate_limit())])
    second = chat_model(FakeLLM(FIRST + SECOND))
    model = routed({"route-1": first, "route-2": second}, [route(1, "a"), route(2, "b")])
    answer, recorder = run_agent(model)
    assert answer.status == AnswerStatus.ANSWERED and first.calls == 1 and second.calls == 1
    assert recorder.text() == FIRST + SECOND  # shown once, from the route that answered


def test_sdk_never_restarts_a_stream_that_already_sent_text():
    broken = Failing(
        chat_model(FakeLLM(FIRST + SECOND)), [sdk_error(503, {})], after_first_event=True
    )
    spare = chat_model(FakeLLM(FIRST + SECOND))
    model = routed({"route-1": broken, "route-2": spare}, [route(1, "a"), route(2, "b")])
    answer, _ = run_agent(model)
    assert spare.calls == 0  # nothing replayed elsewhere
    assert answer.status == AnswerStatus.EVIDENCE_ONLY  # the ranked clips are still returned
    assert answer.failure == AnswerFailure.LLM_UNAVAILABLE


def test_a_tool_already_run_is_not_repeated_when_the_next_turn_moves():
    tool = FixtureSearch()
    # Route 1 asks for the tool, then is rate-limited on the following turn.
    first = Failing(
        chat_model(FakeLLM([search()], FIRST + SECOND)), [None, sdk_error(429, rate_limit())]
    )
    second_llm = FakeLLM(FIRST + SECOND)
    model = routed(
        {"route-1": first, "route-2": chat_model(second_llm)}, [route(1, "a"), route(2, "b")]
    )
    answer, recorder = run_agent(model, [tool])
    assert answer.status == AnswerStatus.ANSWERED
    assert len(tool.calls) == 1  # ran once
    messages = second_llm.seen[0][0]
    assert any(m.role == "tool" for m in messages)  # route 2 continued with its result
    assert [c["state"] for c in recorder.of("tool")] == ["running", "completed"]


def test_sdk_reports_unavailable_when_every_project_is_limited():
    limited = [Failing(chat_model(FakeLLM("x")), [sdk_error(429, DAILY)] * 3) for _ in range(2)]
    model = routed(
        dict(zip(["route-1", "route-2"], limited, strict=True)), [route(1, "a"), route(2, "b")]
    )
    answer, _ = run_agent(model)
    assert answer.status == AnswerStatus.EVIDENCE_ONLY  # the ranked clips are still returned
    assert answer.failure == AnswerFailure.LLM_UNAVAILABLE
    assert [m.calls for m in limited] == [1, 1]


def test_cancelling_a_call_does_not_retry_it():
    class Hanging(Model):
        model, calls = "gemini-x", 0

        async def get_response(self, *args, **kwargs):
            raise NotImplementedError

        async def stream_response(self, *args, **kwargs):
            self.calls += 1
            await asyncio.sleep(30)
            yield None

    hanging, spare = Hanging(), chat_model(FakeLLM("x"))
    model = routed({"route-1": hanging, "route-2": spare}, [route(1, "a"), route(2, "b")])

    async def consume():
        async for _ in model.stream_response(None, "q", None, [], None, [], None):
            pass

    async def main():
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert hanging.calls == 1 and spare.calls == 0


class Slow(Model):
    """Sends `first` events at once, then waits `delay` seconds before the next one."""

    model = "gemini-x"

    def __init__(self, delay, first=0):
        self.delay, self.first, self.calls, self.closed = delay, first, 0, False

    async def get_response(self, *args, **kwargs):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return "late"

    async def stream_response(self, *args, **kwargs):
        self.calls += 1
        try:
            for n in range(self.first):
                yield n
            await asyncio.sleep(self.delay)
            yield "late"
        finally:
            self.closed = True


def timed(models, routes, budget):
    """A routed model on the real clock, as in production."""
    return RoutedChatModel(
        policy(routes, time.time), budget_seconds=budget, models=models, clock=time.monotonic
    )


def collect(model):
    async def run():
        return [event async for event in model.stream_response(None, "q", None, [], None, [])]

    return asyncio.run(run())


def test_a_slow_call_ends_at_the_router_budget():
    slow = Slow(delay=3)
    model = timed({"route-1": slow}, [route(1, "a")], budget=0.02)
    started = time.monotonic()
    with pytest.raises(LLMError) as error:
        asyncio.run(model.get_response())
    assert error.value.code == LLMErrorCode.TIMEOUT
    assert time.monotonic() - started < 1.5 and slow.calls == 1


def test_a_slow_stream_ends_at_the_router_budget_and_is_closed():
    for first in (0, 2):  # before any event, and after some were sent
        slow = Slow(delay=3, first=first)
        model = timed({"route-1": slow}, [route(1, "a")], budget=0.05)
        started = time.monotonic()
        with pytest.raises(LLMError) as error:
            collect(model)
        assert error.value.code == LLMErrorCode.TIMEOUT
        assert time.monotonic() - started < 1.5  # an unbounded call takes 3 s
        assert slow.closed  # the provider stream is not left open


def test_the_budget_covers_every_attempt_and_wait():
    # Route 1 is rate-limited after 50 ms; route 2 gets only what is left of 300 ms.
    # Margins are wide: Windows timers are only about 15 ms precise.
    class LimitedLater(Slow):
        async def stream_response(self, *args, **kwargs):
            self.calls += 1
            await asyncio.sleep(0.05)
            raise sdk_error(429, rate_limit())
            yield  # an async generator

    first, second = LimitedLater(0), Slow(delay=5)
    model = timed({"route-1": first, "route-2": second}, [route(1, "a"), route(2, "b")], 0.3)
    started = time.monotonic()
    with pytest.raises(LLMError) as error:
        collect(model)
    assert error.value.code == LLMErrorCode.TIMEOUT
    assert (first.calls, second.calls) == (1, 1) and second.closed
    assert time.monotonic() - started < 1.5  # far below the 5 s the second route wants


def test_a_stream_within_budget_is_unchanged():
    model = timed({"route-1": Slow(delay=0.0, first=3)}, [route(1, "a")], budget=5)
    assert collect(model) == [0, 1, 2, "late"]


def test_cancelling_a_stream_closes_the_provider_stream():
    slow = Slow(delay=30, first=1)
    model = timed({"route-1": slow}, [route(1, "a")], budget=60)

    async def main():
        async def consume():
            async for _ in model.stream_response(None, "q", None, [], None, []):
                pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert slow.calls == 1 and slow.closed


def test_sdk_non_streaming_calls_use_the_same_policy():
    class Answers(Model):
        model = "gemini-x"

        def __init__(self, result):
            self.result, self.calls = result, 0

        async def get_response(self, *args, **kwargs):
            self.calls += 1
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

        def stream_response(self, *args, **kwargs):
            raise NotImplementedError

    first, second = Answers(sdk_error(429, rate_limit())), Answers("response")
    model = routed({"route-1": first, "route-2": second}, [route(1, "a"), route(2, "b")])
    assert asyncio.run(model.get_response()) == "response"
    assert (first.calls, second.calls) == (1, 1)
