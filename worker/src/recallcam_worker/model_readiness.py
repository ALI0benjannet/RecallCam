"""Legacy discovery/warm-up helpers, retained for compatibility.

The normal telemetry collector no longer imports or calls this module. Model health
is read from cached observations; only explicit refresh or actual inference contacts
a provider. Do not reintroduce this helper into periodic collection.
"""

import hashlib
import json
import struct
import time
import zlib
from concurrent.futures import Future
from datetime import UTC, datetime
from threading import Thread

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from recallcam_shared.database.connection import database_url
from recallcam_shared.inference.llm_router import vision_routes
from recallcam_shared.inference.vlm import HttpVLMClient, VLMImage
from recallcam_shared.system_health import ServiceCheck
from recallcam_worker.claims import CLAIM_LOCK


def warm_image() -> VLMImage:
    """A generated plain grey 64px PNG; never footage, captions or user data."""

    def chunk(kind, payload):
        return (
            struct.pack("!I", len(payload))
            + kind
            + payload
            + struct.pack("!I", zlib.crc32(kind + payload))
        )

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", 64, 64, 8, 2, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress((b"\0" + b"\x80" * 192) * 64)) + chunk(b"IEND", b"")
    return VLMImage(data, "image/png")


def idle_model_slot(settings, action):
    """Hold P03 admission's advisory lock; no indexing job can start during warm-up."""
    engine = create_engine(
        database_url(settings),
        hide_parameters=True,
        connect_args={"connect_timeout": 2},
        poolclass=NullPool,
    )
    try:
        with engine.connect() as connection:
            connection.execute(text("SET statement_timeout = '1500ms'"))
            locked = connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": CLAIM_LOCK}
            )
            connection.commit()
            if not locked:
                return None
            try:
                if connection.scalar(
                    text("SELECT EXISTS (SELECT 1 FROM jobs WHERE status = 'running')")
                ):
                    return None
                connection.commit()
                return action()
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": CLAIM_LOCK})
                connection.commit()
    finally:
        engine.dispose()


def _submit(action):
    future = Future()

    def run():
        try:
            future.set_result(action())
        except Exception as error:
            future.set_exception(error)

    Thread(target=run, name="vlm-warmup", daemon=True).start()
    return future


class ModelReadiness:
    def __init__(
        self,
        settings,
        *,
        transport=None,
        allow_warmup=False,
        submit=_submit,
        idle_runner=idle_model_slot,
        clock=time.monotonic,
    ):
        self.settings, self.transport = settings, transport
        self.allow_warmup, self.submit, self.idle_runner, self.clock = (
            allow_warmup,
            submit,
            idle_runner,
            clock,
        )
        self.future, self.retry_at, self.last_failure = None, 0.0, False

    def _url(self, name):
        base = str(getattr(self.settings, name + "_base_url")).rstrip("/")
        return base + (
            "/api/v1/models"
            if getattr(self.settings, name + "_api_style") == "lmstudio-native"
            else "/models"
        )

    def _get(self, name, *, body=False):
        key = (
            vision_routes(self.settings)[0].api_key if name == "vlm" else self.settings.llm_api_key
        ).get_secret_value()
        deadline = time.monotonic() + 2
        with httpx.Client(timeout=1, follow_redirects=False, transport=self.transport) as http:
            with http.stream(
                "GET",
                self._url(name),
                headers={
                    "Accept-Encoding": "identity",
                    **({"Authorization": "Bearer " + key} if key else {}),
                },
            ) as response:
                response.raise_for_status()
                if not body:
                    return None
                content = bytearray()
                for part in response.iter_bytes():
                    content.extend(part)
                    if len(content) > 1024**2 or time.monotonic() > deadline:
                        raise ValueError("Discovery limit exceeded")
                document = json.loads(content)
                models = document["models"]
                if not isinstance(models, list) or len(models) > 2048:
                    raise ValueError("Invalid model list")
                return models

    def _instances(self, models):
        chosen = self.settings.vlm_model_id.strip()
        for model in models:
            instances = model.get("loaded_instances", [])
            if not isinstance(instances, list):
                raise ValueError("Invalid model instances")
            ids = [i["id"] for i in instances]
            if model.get("key") == chosen or chosen in ids:
                if (
                    model.get("type", "llm") != "llm"
                    or model.get("capabilities", {}).get("vision") is False
                ):
                    raise ValueError("Selected model is not vision-capable")
                if any(not isinstance(i, str) or not i or len(i) > 256 for i in ids):
                    raise ValueError("Invalid model identity")
                return sorted(ids)
        return None

    def _marker(self):
        identity = str(self.settings.vlm_base_url) + "\n" + self.settings.vlm_model_id
        return "recallcam:models:warmed:" + hashlib.sha256(identity.encode()).hexdigest()

    def _warm(self, redis):
        def infer():
            # Recheck inside the global idle slot: another worker may have warmed it.
            current = self._instances(self._get("vlm", body=True))
            marker = redis.get(self._marker())
            if isinstance(marker, (str, bytes)) and len(marker) <= 2048:
                try:
                    previous = json.loads(marker)
                    at = datetime.fromisoformat(previous["at"])
                    if (
                        current
                        and previous["instances"] == current
                        and at.tzinfo
                        and -5 <= (datetime.now(UTC) - at).total_seconds() <= 86400
                    ):
                        return True
                except (ValueError, KeyError, TypeError):
                    pass
            settings = self.settings.model_copy(
                update={
                    "vlm_max_output_tokens": 64,
                    "vlm_max_retries": 0,
                    "vlm_timeout_seconds": self.settings.vlm_warmup_timeout_seconds,
                }
            )
            with HttpVLMClient(settings, transport=self.transport) as client:
                client.describe(
                    system="This is a service warm-up. Reply only OK.",
                    prompt="Reply OK for this plain synthetic image.",
                    images=[warm_image()],
                )
            instances = self._instances(self._get("vlm", body=True))
            if not instances:
                raise ValueError("Model residency not confirmed after warm-up")
            redis.set(
                self._marker(),
                json.dumps({"instances": instances, "at": datetime.now(UTC).isoformat()}),
                ex=86400,
            )
            return True

        return self.idle_runner(self.settings, infer)

    def checks(self, redis):
        checks = []
        for name in ("vlm", "llm"):
            if not self.settings.health_model_probes_enabled:
                checks.append(
                    ServiceCheck(
                        name=name,
                        status="not_checked",
                        phase="disabled",
                        message="Model service checks disabled.",
                    )
                )
                continue
            try:
                if name == "llm":
                    self._get(name)
                    checks.append(
                        ServiceCheck(
                            name=name,
                            status="healthy",
                            connected=True,
                            phase="reachable",
                            message="LLM server reachable; inference unverified."
                            + (
                                " No model selected."
                                if not self.settings.llm_model_id.strip()
                                else ""
                            ),
                        )
                    )
                    continue
                if not self.settings.vlm_model_id.strip():
                    checks.append(
                        ServiceCheck(
                            name=name,
                            status="unhealthy",
                            connected=None,
                            phase="missing",
                            message="Select the VLM model in configuration.",
                        )
                    )
                    continue
                if self.settings.vlm_api_style != "lmstudio-native":
                    self._get(name)
                    checks.append(
                        ServiceCheck(
                            name=name,
                            status="healthy",
                            connected=True,
                            phase="reachable",
                            message="Reachable; residency checks require native LM Studio.",
                        )
                    )
                    continue
                instances = self._instances(self._get(name, body=True))
                checks.append(self._vlm(instances, redis))
            except Exception:
                checks.append(
                    ServiceCheck(
                        name=name,
                        status="unhealthy",
                        connected=False,
                        phase="failed",
                        message="Model discovery failed, access denied or response invalid.",
                    )
                )
        return checks

    def _vlm(self, instances, redis):
        if instances is None:
            return ServiceCheck(
                name="vlm",
                status="unhealthy",
                connected=True,
                loaded=False,
                phase="missing",
                message="Configured VLM is not available in LM Studio.",
            )
        just_warmed = False
        if self.future is not None and self.future.done():
            try:
                outcome = self.future.result()
                self.last_failure = False
                just_warmed = outcome is True
                self.retry_at = (
                    self.clock() + 10 if outcome is None or (just_warmed and not instances) else 0
                )
            except Exception:
                self.last_failure = True
                self.retry_at = self.clock() + self.settings.vlm_warmup_retry_seconds
            self.future = None
        marker = redis.get(self._marker())
        warmed_at = None
        if isinstance(marker, (str, bytes)) and len(marker) <= 2048:
            try:
                value = json.loads(marker)
                if instances and value["instances"] == instances:
                    warmed_at = datetime.fromisoformat(value["at"])
                    if (
                        warmed_at.tzinfo is None
                        or not -5 <= (datetime.now(UTC) - warmed_at).total_seconds() <= 86400
                    ):
                        warmed_at = None
            except (ValueError, TypeError, KeyError):
                pass
        if not instances and not just_warmed and self.future is None:
            redis.delete(self._marker())
        if warmed_at:
            return ServiceCheck(
                name="vlm",
                status="healthy",
                connected=True,
                loaded=True,
                phase="ready",
                warmed_at=warmed_at,
                message="LM Studio reports the VLM loaded. Synthetic warm-up completed.",
            )
        if self.allow_warmup and self.settings.vlm_startup_warmup_enabled:
            if self.future is None and self.clock() >= self.retry_at:
                self.last_failure = False
                self.future = self.submit(lambda: self._warm(redis))
            phase = (
                "warming"
                if self.future is not None
                else "failed" if self.last_failure else "deferred"
            )
            return ServiceCheck(
                name="vlm",
                status="unhealthy" if phase == "failed" else "not_checked",
                connected=True,
                loaded=bool(instances),
                phase=phase,
                message={
                    "warming": "VLM warm-up requested; loading or first inference may take time.",
                    "deferred": "Warm-up waits for indexing to be idle.",
                    "failed": "Warm-up failed; a bounded retry will follow.",
                }[phase],
            )
        return ServiceCheck(
            name="vlm",
            status="healthy" if instances else "not_checked",
            connected=True,
            loaded=bool(instances),
            phase="loaded" if instances else "unloaded",
            message=(
                "LM Studio reports the model loaded; warm-up not checked."
                if instances
                else "Server reachable; the configured VLM is unloaded."
            ),
        )
