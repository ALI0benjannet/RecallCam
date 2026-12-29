"""R08 text-LLM router: one routing policy for the HTTP client and the answering agent.

A route is one authorized credential on one OpenAI-compatible endpoint, tied to the
quota project it bills. A rate limit cools down the whole configured project:
two keys of one project are never treated
as two capacities. A call tries the first eligible route, retries transient failures
with bounded backoff, and moves to another project only after a rate limit, a daily
quota or an exhausted retry budget; it never cycles through every key and never waits
past its budget.

With the router off, `LLM_API_KEYS` gives ordered failover between keys on the single
LLM_* endpoint: each key at most once per call, a refused key disabled until restart.
Keys are named by position only (`key #1`), never by value.

Cooldowns hold only a hash of the project name, its end time and its kind. They are
shared through Redis between the backend processes and the worker when the router is
enabled; credentials never leave the process that loaded them.
"""

import hashlib
import ipaddress
import json
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from recallcam_shared.settings import MAX_LLM_ROUTES, Settings

logger = logging.getLogger(__name__)

LOCAL_PROJECT = "local"
MAX_BACKOFF_SECONDS = 8.0
_LOCAL_HOSTS = {"localhost", "host.docker.internal"}


class LLMErrorCode(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"
    AUTHENTICATION = "AUTHENTICATION"
    REJECTED = "REJECTED"  # the provider refused the request; retrying cannot help
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"  # every eligible project is cooling down
    INVALID_RESPONSE = "INVALID_RESPONSE"


class LLMError(RuntimeError):
    """Sanitized: messages never hold prompts, response bodies, keys or project names."""

    def __init__(self, code: LLMErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Route:
    name: str  # "route-1"…, safe to log
    project: str  # the quota project the credential bills
    base_url: str
    model_id: str
    api_key: SecretStr = field(repr=False)

    @property
    def project_key(self) -> str:
        return project_key(self.project)


def project_key(project: str) -> str:
    return hashlib.sha256(project.encode("utf-8")).hexdigest()[:16]


def api_keys(settings: Settings) -> list[SecretStr]:
    """`LLM_API_KEYS` in order, blanks and repeats dropped. Values are never logged."""
    keys: list[SecretStr] = []
    seen: set[str] = set()
    for part in settings.llm_api_keys.get_secret_value().split(","):
        value = part.strip()
        if value and value not in seen:
            seen.add(value)
            keys.append(SecretStr(value))
    return keys


def key_mode(settings: Settings) -> bool:
    """Ordered key failover on the single LLM_* endpoint; the router's routes win when on."""
    return not settings.llm_router_enabled and bool(api_keys(settings))


def routes_from(settings: Settings) -> list[Route]:
    """The configured routes, in priority order. Raises LLMError when they cannot run."""
    if not settings.llm_router_enabled:
        if not settings.llm_model_id.strip():
            raise LLMError(LLMErrorCode.NOT_CONFIGURED, "Set LLM_MODEL_ID to a served model.")
        base_url = str(settings.llm_base_url).rstrip("/")
        model_id = settings.llm_model_id.strip()
        keys = api_keys(settings)
        if not keys:  # LLM_API_KEYS empty: the single LLM_API_KEY, as before
            return [
                Route(
                    name="route-1",
                    project=LOCAL_PROJECT,
                    base_url=base_url,
                    model_id=model_id,
                    api_key=settings.llm_api_key,
                )
            ]
        # One cooldown per key: name each key's own quota project with LLM_ROUTE_<n>_*.
        key_routes = [
            Route(
                name=f"key #{n}",
                project=f"api-key-{n}",
                base_url=base_url,
                model_id=model_id,
                api_key=key,
            )
            for n, key in enumerate(keys, start=1)
        ]
        _require_approval(key_routes, settings)
        return key_routes
    routes = []
    for index in range(1, MAX_LLM_ROUTES + 1):
        key: SecretStr = getattr(settings, f"llm_route_{index}_api_key")
        project = getattr(settings, f"llm_route_{index}_project").strip()
        if not key.get_secret_value() and not project:
            continue
        name = f"route-{index}"
        if not key.get_secret_value() or not project:
            raise LLMError(
                LLMErrorCode.NOT_CONFIGURED,
                f"LLM {name} needs both LLM_ROUTE_{index}_API_KEY and LLM_ROUTE_{index}_PROJECT.",
            )
        base_url = getattr(settings, f"llm_route_{index}_base_url")
        model_id = getattr(settings, f"llm_route_{index}_model_id").strip()
        routes.append(
            Route(
                name=name,
                project=project,
                base_url=str(base_url or settings.llm_base_url).rstrip("/"),
                model_id=model_id or settings.llm_model_id.strip(),
                api_key=key,
            )
        )
    if not routes:
        raise LLMError(
            LLMErrorCode.NOT_CONFIGURED,
            "LLM_ROUTER_ENABLED needs at least one LLM_ROUTE_<n>_API_KEY and _PROJECT.",
        )
    if any(not route.model_id for route in routes):
        raise LLMError(LLMErrorCode.NOT_CONFIGURED, "Set LLM_MODEL_ID or LLM_ROUTE_<n>_MODEL_ID.")
    _require_approval(routes, settings)
    return routes


def _require_approval(routes: list[Route], settings: Settings) -> None:
    external = [route.name for route in routes if not _is_local(route.base_url)]
    if external and not settings.llm_external_provider_approved:
        raise LLMError(
            LLMErrorCode.NOT_CONFIGURED,
            "An LLM route reaches an external provider. Questions, captions and summaries "
            "would leave the deployment: set LLM_EXTERNAL_PROVIDER_APPROVED=true only after "
            "the team approved that provider for this data.",
        )


def _is_local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host in _LOCAL_HOSTS or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


# --- What a failure means -----------------------------------------------------------


class FailureKind(StrEnum):
    RATE_LIMIT = "rate_limit"  # temporary: per-minute limits or an overloaded project
    DAILY_QUOTA = "daily_quota"  # resets at the deployment's configured quota midnight
    TRANSIENT = "transient"  # timeout, connection or server error
    CREDENTIAL = "credential"  # this key was refused; another route may still work
    FATAL = "fatal"  # the request itself is wrong; no route can help


@dataclass(frozen=True)
class Failure:
    kind: FailureKind
    error: LLMError
    retry_after: float | None = None  # seconds, from Retry-After or structured retry metadata


def failure_of_status(
    status: int, headers: Any = None, body: Any = None, *, now: datetime | None = None
) -> Failure:
    """Classify an HTTP error from the provider's documented details. Never keeps the body."""
    if status == 429:
        quota_ids, delay = _quota_details(body)
        delay = _header_delay(headers, now) or delay
        if any("perday" in q.lower() or "daily" in q.lower() for q in quota_ids):
            return Failure(
                FailureKind.DAILY_QUOTA,
                LLMError(LLMErrorCode.RATE_LIMITED, "The daily LLM quota is spent."),
                delay,
            )
        return Failure(
            FailureKind.RATE_LIMIT,
            LLMError(LLMErrorCode.RATE_LIMITED, "The LLM service is rate-limiting requests."),
            delay,
        )
    if status in (401, 403) or (status == 400 and _invalid_key(body)):
        return Failure(
            FailureKind.CREDENTIAL,
            LLMError(LLMErrorCode.AUTHENTICATION, "The LLM service refused the credential."),
        )
    if status in (408, 500, 502, 503, 504):
        return Failure(
            FailureKind.TRANSIENT,
            LLMError(LLMErrorCode.UNAVAILABLE, f"The LLM service returned HTTP {status}."),
            _header_delay(headers, now),
        )
    return Failure(
        FailureKind.FATAL,
        LLMError(
            LLMErrorCode.REJECTED,
            f"The LLM service returned HTTP {status}; check the base URL and model ID.",
        ),
    )


def transient(code: LLMErrorCode, message: str) -> Failure:
    return Failure(FailureKind.TRANSIENT, LLMError(code, message))


_INVALID_KEY_REASONS = {"API_KEY_INVALID", "API_KEY_EXPIRED"}
_INVALID_KEY_WORDS = ("api key not valid", "invalid api key", "api key expired")


def _error_object(body: Any) -> dict:
    if isinstance(body, (bytes, str)):
        try:
            body = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return {}
    if isinstance(body, list):  # the OpenAI-compatible endpoint may wrap it in a list
        body = body[0] if body else {}
    error = body.get("error", body) if isinstance(body, dict) else {}
    return error if isinstance(error, dict) else {}


def _invalid_key(body: Any) -> bool:
    """A 400 that explicitly reports an invalid API key. The body is read, never kept."""
    error = _error_object(body)
    if str(error.get("code", "")).lower() == "invalid_api_key":  # OpenAI-style
        return True
    details = error.get("details")
    for detail in details if isinstance(details, list) else []:
        if (
            isinstance(detail, dict)
            and str(detail.get("@type", "")).endswith(".ErrorInfo")
            and detail.get("reason") in _INVALID_KEY_REASONS
        ):
            return True
    message = str(error.get("message", "")).lower()
    return any(words in message for words in _INVALID_KEY_WORDS)


def _quota_details(body: Any) -> tuple[list[str], float | None]:
    """Quota identifiers and retry delays from structured provider error details."""
    details = _error_object(body).get("details")
    quota_ids: list[str] = []
    delay = None
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict):
            continue
        kind = str(detail.get("@type", ""))
        if kind.endswith(".QuotaFailure"):
            for violation in detail.get("violations") or []:
                if isinstance(violation, dict):
                    quota_ids.append(str(violation.get("quotaId", "")))
                    quota_ids.append(str(violation.get("quotaMetric", "")))
        elif kind.endswith(".RetryInfo"):
            delay = _duration(detail.get("retryDelay"))
    return quota_ids, delay


def _duration(value: Any) -> float | None:
    if isinstance(value, str) and value.endswith("s"):
        try:
            seconds = float(value[:-1])
        except ValueError:
            return None
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    return None


def _header_delay(headers: Any, now: datetime | None) -> float | None:
    value = str((headers or {}).get("retry-after", "") or "").strip()
    if not value:
        return None
    if value.isdecimal():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - (now or datetime.now(UTC))).total_seconds())


def next_quota_day(now: datetime, timezone: str = "UTC") -> datetime:
    zone = ZoneInfo(timezone)
    local = now.astimezone(zone)
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time())
    return midnight.replace(tzinfo=zone).astimezone(UTC)


# --- Shared cooldowns ---------------------------------------------------------------


class Cooldowns(Protocol):
    def until(self, project: str) -> float | None:
        """Wall-clock end of the project's cooldown, or None."""

    def block(self, project: str, until: float, kind: FailureKind) -> None: ...


class MemoryCooldowns:
    """Per-process cooldowns. Thread-safe; a later end always wins."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._ends: dict[str, float] = {}
        self._lock = threading.Lock()

    def until(self, project: str) -> float | None:
        with self._lock:
            end = self._ends.get(project_key(project))
            return end if end is not None and end > self._clock() else None

    def block(self, project: str, until: float, kind: FailureKind) -> None:
        key = project_key(project)
        with self._lock:
            self._ends[key] = max(until, self._ends.get(key, 0.0))


# Runs inside Redis, so no other writer acts between the read and the write. Keeps the
# stored cooldown, and its TTL, when it already ends at least as late as the new one.
# `until` is a Lua keyword, hence the bracket access.
LATER_END_WINS = """
local current = redis.call('GET', KEYS[1])
if current then
  local ok, stored = pcall(cjson.decode, current)
  if ok and type(stored) == 'table' and tonumber(stored['until'])
      and tonumber(stored['until']) >= tonumber(ARGV[2]) then
    return 0
  end
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[3])
return 1
"""


class RedisCooldowns:
    """Cooldowns shared by every backend process and the worker. Stores no credential.

    A Redis failure falls back to this process's own cooldowns: routing keeps working,
    only less informed.
    """

    PREFIX = "recallcam:llm:cooldown:"

    def close(self) -> None:
        self._redis.close()

    def __init__(self, redis: Any, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis
        self._clock = clock
        self._local = MemoryCooldowns(clock)
        self._warned = False

    def until(self, project: str) -> float | None:
        local = self._local.until(project)
        try:
            shared = self._shared(project)
        except Exception:  # noqa: BLE001 - any Redis client error; the URL holds secrets
            self._warn()
            return local
        ends = [end for end in (local, shared) if end is not None and end > self._clock()]
        return max(ends) if ends else None

    def block(self, project: str, until: float, kind: FailureKind) -> None:
        self._local.block(project, until, kind)
        ttl_ms = max(1, math.ceil((until - self._clock()) * 1000))
        value = json.dumps({"until": until, "kind": kind.value})
        try:
            # One atomic step: two processes blocking at once never let the shorter end win.
            self._redis.eval(
                LATER_END_WINS, 1, self.PREFIX + project_key(project), value, repr(until), ttl_ms
            )
        except Exception:  # noqa: BLE001
            self._warn()

    def _shared(self, project: str) -> float | None:
        raw = self._redis.get(self.PREFIX + project_key(project))
        try:
            return float(json.loads(raw)["until"]) if raw else None
        except (ValueError, KeyError, TypeError):
            return None

    def _warn(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("LLM cooldowns are not shared: Redis is unreachable.")


def cooldowns_for(settings: Settings) -> Cooldowns:
    """Shared cooldowns with the router or several keys; one key on one server needs none."""
    if not settings.llm_router_enabled and len(api_keys(settings)) < 2:
        return MemoryCooldowns()
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )
    return RedisCooldowns(redis)


# --- The policy -----------------------------------------------------------------------


@dataclass(frozen=True)
class RouterLimits:
    max_retries: int  # retries of one route after a transient failure or a short limit
    max_switches: int  # moves to another route within one call
    default_cooldown: float  # a 429 that gives no delay

    @classmethod
    def from_settings(cls, settings: Settings) -> "RouterLimits":
        return cls(
            max_retries=settings.llm_max_retries,
            max_switches=settings.llm_router_max_switches,
            default_cooldown=settings.llm_router_cooldown_seconds,
        )


NO_KEY_LEFT = (
    "No LLM API key is available: every configured key is rate-limited or was refused. "
    "Try again later, or check LLM_API_KEYS."
)


class RefusedKeys:
    """Keys a provider refused, disabled until the process restarts.

    Holds a SHA-256 digest of each refused key, in this process's memory only: never logged,
    written or returned. Shared by every policy of the process, since some callers build a
    new policy per call.
    """

    def __init__(self) -> None:
        self._digests: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _digest(route: Route) -> str:
        return hashlib.sha256(route.api_key.get_secret_value().encode("utf-8")).hexdigest()

    def refuse(self, route: Route) -> None:
        with self._lock:
            self._digests.add(self._digest(route))

    def refused(self, route: Route) -> bool:
        with self._lock:
            return self._digest(route) in self._digests

    def clear(self) -> None:  # tests only; a restart does this in production
        with self._lock:
            self._digests.clear()


REFUSED_KEYS = RefusedKeys()


class RoutePolicy:
    """Shared by every call of one process. Each call gets its own `Attempts`.

    With `keys_mode` (`LLM_API_KEYS`), a call tries each key at most once, a refused key
    stays disabled until restart, and timeouts or server errors retry on the same key.
    """

    def __init__(
        self,
        routes: list[Route],
        cooldowns: Cooldowns,
        limits: RouterLimits,
        *,
        wall: Callable[[], float] = time.time,
        quota_timezone: str = "UTC",
        keys_mode: bool = False,
        refused: RefusedKeys = REFUSED_KEYS,
    ) -> None:
        if not routes:
            raise LLMError(LLMErrorCode.NOT_CONFIGURED, "No LLM route is configured.")
        self.routes = routes
        self.cooldowns = cooldowns
        self.limits = limits
        self.wall = wall
        ZoneInfo(quota_timezone)
        self.quota_timezone = quota_timezone
        self.keys_mode = keys_mode
        self.refused = refused

    def start(self, budget: float, clock: Callable[[], float]) -> "Attempts":
        return Attempts(self, deadline=clock() + budget, clock=clock)

    def eligible(self, skip: set[str]) -> Route | None:
        blocked: dict[str, bool] = {}
        for route in self.routes:
            if route.name in skip:
                continue
            if self.keys_mode and self.refused.refused(route):
                continue
            if route.project not in blocked:
                blocked[route.project] = self.cooldowns.until(route.project) is not None
            if not blocked[route.project]:
                return route
        return None

    def cool_down(self, route: Route, failure: Failure) -> float:
        """Block the route's project; return the wall-clock end."""
        now = self.wall()
        if failure.kind == FailureKind.DAILY_QUOTA:
            until = next_quota_day(
                datetime.fromtimestamp(now, UTC), self.quota_timezone
            ).timestamp()
        else:
            until = now + (
                failure.retry_after
                if failure.retry_after is not None
                else self.limits.default_cooldown
            )
        self.cooldowns.block(route.project, until, failure.kind)
        logger.warning("LLM %s is cooling down (%s).", route.name, failure.kind.value)
        return until


@dataclass
class Attempts:
    """One call's walk through the routes, within its own deadline."""

    policy: RoutePolicy
    deadline: float  # on `clock`
    clock: Callable[[], float]
    route: Route | None = None
    retries: int = 0
    switches: int = 0
    _skipped: set[str] = field(default_factory=set)  # refused credentials, this call only

    def first(self) -> Route:
        route = self.policy.eligible(self._skipped)
        if route is None:
            raise LLMError(
                LLMErrorCode.RATE_LIMITED,
                (
                    NO_KEY_LEFT
                    if self.policy.keys_mode
                    else "Every configured LLM project is rate-limited; try again later."
                ),
            )
        self.route = route
        return route

    def remaining(self) -> float:
        return self.deadline - self.clock()

    def after(self, failure: Failure) -> tuple[Route, float]:
        """The route to try next and how long to wait first; raises the error to give up."""
        route = self.route
        assert route is not None, "call first() before after()"
        keys_mode = self.policy.keys_mode
        if failure.kind == FailureKind.FATAL:
            raise failure.error
        if failure.kind == FailureKind.CREDENTIAL:
            self._skipped.add(route.name)
            if keys_mode:
                self.policy.refused.refuse(route)
                logger.warning("LLM %s was refused; disabled until restart.", route.name)
            else:
                logger.warning("LLM %s refused its credential.", route.name)
        elif failure.kind in (FailureKind.RATE_LIMIT, FailureKind.DAILY_QUOTA):
            self.policy.cool_down(route, failure)
            if keys_mode:
                self._skipped.add(route.name)  # each key at most once per call

        if keys_mode:  # timeouts and server errors stay on the same key
            moved = failure.kind != FailureKind.TRANSIENT
        else:
            moved = (
                failure.kind != FailureKind.TRANSIENT
                or self.retries >= self.policy.limits.max_retries
            )
        if moved and self.switches < self.policy.limits.max_switches:
            # A rate-limited project is now blocked, so its other keys are skipped too:
            # keys of one project share its quota.
            other = self.policy.eligible(self._skipped | {route.name})
            if other is not None:
                self.switches += 1
                self.retries = 0
                self.route = other
                logger.info("LLM call moved from %s to %s.", route.name, other.name)
                return other, 0.0

        if failure.kind in (FailureKind.CREDENTIAL, FailureKind.DAILY_QUOTA):
            raise self._exhausted(failure)
        if keys_mode and failure.kind == FailureKind.RATE_LIMIT:
            raise self._exhausted(failure)  # no other key: say so instead of waiting
        if self.retries >= self.policy.limits.max_retries:
            raise self._exhausted(failure)
        if failure.kind == FailureKind.RATE_LIMIT:
            end = self.policy.cooldowns.until(route.project)
            delay = 0.0 if end is None else max(0.0, end - self.policy.wall())
        else:
            delay = min(failure.retry_after or 0.5 * 2**self.retries, MAX_BACKOFF_SECONDS)
        if delay >= self.remaining():
            raise self._exhausted(failure)  # never wait past the call's deadline
        self.retries += 1
        return route, delay

    def _exhausted(self, failure: Failure) -> LLMError:
        if self.policy.keys_mode and failure.kind == FailureKind.CREDENTIAL:
            return LLMError(LLMErrorCode.AUTHENTICATION, NO_KEY_LEFT)
        if failure.kind in (FailureKind.RATE_LIMIT, FailureKind.DAILY_QUOTA):
            return LLMError(
                LLMErrorCode.RATE_LIMITED,
                (
                    NO_KEY_LEFT
                    if self.policy.keys_mode
                    else "Every configured LLM project is rate-limited; try again later."
                ),
            )
        return failure.error


def policy_for(
    settings: Settings,
    cooldowns: Cooldowns | None = None,
    *,
    wall: Callable[[], float] = time.time,
    refused: RefusedKeys = REFUSED_KEYS,
    vision: bool = False,
) -> RoutePolicy:
    routes = vision_routes(settings) if vision else routes_from(settings)
    limits = RouterLimits.from_settings(settings)
    if vision:
        limits = replace(limits, max_retries=settings.vlm_max_retries)
    keys = key_mode(settings)
    if keys:  # each key once: LLM_ROUTER_MAX_SWITCHES belongs to the router's routes
        limits = replace(limits, max_switches=len(routes) - 1)
    return RoutePolicy(
        routes,
        cooldowns if cooldowns is not None else cooldowns_for(settings),
        limits,
        wall=wall,
        quota_timezone=settings.llm_quota_timezone,
        keys_mode=keys,
        refused=refused,
    )


def vision_routes(settings: Settings) -> list[Route]:
    """Keep footage pinned to the configured VLM destination, including during failover."""
    base = str(settings.vlm_base_url).rstrip("/")
    model = settings.vlm_model_id.strip()
    if not model:
        raise LLMError(LLMErrorCode.NOT_CONFIGURED, "Set VLM_MODEL_ID to a served model.")
    if not settings.llm_router_enabled and not key_mode(settings):
        # A separate, unauthenticated endpoint must never receive the text server's key.
        key = (
            settings.llm_api_key
            if base == str(settings.llm_base_url).rstrip("/")
            else SecretStr("")
        )
        return [Route("vision", LOCAL_PROJECT, base, model, key)]
    matches = [
        route
        for route in routes_from(settings)
        if route.base_url == base and route.model_id == model
    ]
    if not matches:
        raise LLMError(
            LLMErrorCode.NOT_CONFIGURED,
            "No approved LLM route matches VLM_BASE_URL and VLM_MODEL_ID.",
        )
    return matches
