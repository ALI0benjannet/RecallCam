"""Last observed model outcome. Reading health never contacts a model provider."""

import hashlib
import json
import logging
from datetime import UTC, datetime
from threading import Lock
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from recallcam_shared.settings import MAX_LLM_ROUTES, Settings
from recallcam_shared.system_health import ServiceCheck

ModelName = Literal["llm", "vlm"]
ModelSource = Literal["manual", "request"]
_local: dict[str, "ModelObservation"] = {}
_lock = Lock()


class ModelObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ModelName
    connected: bool
    checked_at: AwareDatetime
    source: ModelSource
    order: int
    error_code: str | None = None

    def public(self, identity: str) -> dict:
        return {
            "name": self.name,
            "connected": self.connected,
            "status": "healthy" if self.connected else "unhealthy",
            "phase": "ready" if self.connected else "failed",
            "loaded": self.connected if self.name == "vlm" else None,
            "warmed_at": None,
            "checked_at": self.checked_at.isoformat(),
            "source": self.source,
            "error_code": self.error_code,
            "configuration_id": identity,
            "message": (
                "Last model request succeeded. Refresh to check again."
                if self.connected
                else (
                    f"Last model request failed ({self.error_code or 'UNAVAILABLE'}). "
                    "Refresh or send a message to retry."
                )
            ),
        }


def configuration_id(settings: Settings, name: ModelName) -> str:
    fields = [
        f"{name}_{suffix}" for suffix in ("base_url", "api_style", "model_id", "model_version")
    ]
    if name == "vlm":
        fields += ["llm_base_url", "llm_model_id"]
    fields += [
        "llm_api_key",
        "llm_api_keys",
        "llm_router_enabled",
        "llm_external_provider_approved",
    ]
    fields += [
        f"llm_route_{n}_{suffix}"
        for n in range(1, MAX_LLM_ROUTES + 1)
        for suffix in ("project", "base_url", "model_id", "api_key")
    ]
    values = []
    for field in fields:
        value = getattr(settings, field)
        values.append(
            value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
        )
    # No credential, endpoint or project name is written to Redis or returned to the UI.
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def observation_key(settings: Settings, name: ModelName) -> str:
    return f"recallcam:models:observed:{name}:{configuration_id(settings, name)}"


def redis_client(settings: Settings):
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )


_STORE = """
local old = redis.call('GET', KEYS[1])
if old then
  local ok, value = pcall(cjson.decode, old)
  if ok and value.order and value.order > tonumber(ARGV[2]) then return 0 end
end
redis.call('SET', KEYS[1], ARGV[1])
return 1
"""


def observe(
    settings: Settings,
    name: ModelName,
    connected: bool,
    *,
    source: ModelSource = "request",
    error_code: str | None = None,
) -> ModelObservation:
    now = datetime.now(UTC)
    item = ModelObservation(
        name=name,
        connected=connected,
        checked_at=now,
        source=source,
        error_code=error_code,
        order=int(now.timestamp() * 1_000_000),
    )
    key = observation_key(settings, name)
    with _lock:
        previous = _local.get(key)
        if previous is None or previous.checked_at <= item.checked_at:
            _local[key] = item
    try:
        with redis_client(settings) as client:
            client.eval(_STORE, 1, key, item.model_dump_json(), item.order)
    except Exception:
        # Telemetry is best effort and must never change the outcome of an inference call.
        logging.getLogger(__name__).debug("Model observation storage unavailable.")
    return item


def read_observation(settings: Settings, name: ModelName) -> dict:
    key = observation_key(settings, name)
    with _lock:
        item = _local.get(key)
    try:
        with redis_client(settings) as client:
            raw = client.get(key)
        if raw and len(raw) <= 4096:
            shared = ModelObservation.model_validate_json(raw)
            if shared.name == name and (item is None or shared.checked_at > item.checked_at):
                item = shared
    except Exception:
        pass
    with _lock:
        previous = _local.get(key)
        if previous is not None and (item is None or previous.checked_at > item.checked_at):
            item = previous
        elif item is not None:
            _local[key] = item
    identity = configuration_id(settings, name)
    if item is not None:
        return item.public(identity)
    return {
        "name": name,
        "connected": None,
        "status": "not_checked",
        "phase": "unknown",
        "loaded": None,
        "warmed_at": None,
        "checked_at": None,
        "source": None,
        "configuration_id": identity,
        "message": "Not checked. Refresh or send a message to observe this model.",
    }


def cached_model_checks(settings: Settings) -> list[ServiceCheck]:
    checks = []
    for name in ("vlm", "llm"):
        value = read_observation(settings, name)
        checks.append(
            ServiceCheck(
                name=name,
                status=value["status"],
                connected=value["connected"],
                loaded=value["loaded"],
                phase=None if value["phase"] == "unknown" else value["phase"],
                message=value["message"],
            )
        )
    return checks
