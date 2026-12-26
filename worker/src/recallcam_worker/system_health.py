"""Read-only periodic telemetry. Never infer, load weights or inspect footage."""

import logging
import os
import shutil
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import boto3
import httpx
from botocore.config import Config
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import create_engine, text

from recallcam_shared.database.connection import database_url
from recallcam_shared.model_observations import cached_model_checks
from recallcam_shared.settings import Settings
from recallcam_shared.system_health import (
    HEALTH_KEY,
    HEALTH_TTL,
    RESOURCE_HISTORY_KEY,
    RESOURCE_HISTORY_LIMIT,
    RESOURCE_HISTORY_SECONDS,
    HealthSnapshot,
    Resources,
    ResourceSample,
    ServiceCheck,
)
from recallcam_worker.metrics import worker_rss_bytes


def counter(path: Path) -> int | None:
    try:
        value = int(path.read_text().strip())
        return value if value >= 0 else None
    except (OSError, ValueError):
        return None


class ResourceSampler:
    def __init__(self, cgroup: Path = Path("/sys/fs/cgroup"), clock=time.monotonic):
        self.cgroup, self.clock = cgroup, clock
        self.previous = None

    def sample(self, scratch: Path) -> Resources:
        cpu = None
        try:
            usage = dict(
                line.split() for line in (self.cgroup / "cpu.stat").read_text().splitlines()
            )
            consumed = int(usage["usage_usec"])
            quota, period = (self.cgroup / "cpu.max").read_text().split()
            available = len(os.sched_getaffinity(0))
            capacity = min(int(quota) / int(period), available) if quota != "max" else available
            now = self.clock()
            if self.previous is not None:
                old_time, old_usage = self.previous
                if now > old_time and consumed >= old_usage and capacity > 0:
                    cpu = min(100, (consumed - old_usage) / 1e6 / (now - old_time) / capacity * 100)
            self.previous = (now, consumed)
        except (OSError, ValueError, KeyError, AttributeError, ZeroDivisionError):
            self.previous = None
        disk_used, disk_total = None, None
        try:
            disk = shutil.disk_usage(scratch)
            disk_used, disk_total = disk.used, disk.total
        except OSError:
            pass
        return Resources(
            container_cpu_percent=cpu,
            container_memory_bytes=counter(self.cgroup / "memory.current"),
            container_memory_limit_bytes=counter(self.cgroup / "memory.max") or None,
            worker_rss_bytes=worker_rss_bytes(),
            scratch_used_bytes=disk_used,
            scratch_total_bytes=disk_total,
        )


def check(name, action, message) -> ServiceCheck:
    try:
        action()
        return ServiceCheck(name=name, status="healthy", message=message)
    except Exception:
        # SDK exceptions can contain credentials, signed URLs and endpoint details.
        return ServiceCheck(name=name, status="unhealthy", message="Probe failed or access denied.")


def probe_services(
    settings, engine, redis, *, transport=None, model_monitor=None
) -> list[ServiceCheck]:
    def postgres():
        with engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '1500ms'"))
            connection.execute(text("SELECT 1"))

    def storage():
        if settings.storage_backend != "s3":
            raise ValueError("Unsupported storage")
        with closing(
            boto3.client(
                "s3",
                endpoint_url=str(settings.s3_endpoint_url),
                aws_access_key_id=settings.s3_access_key_id.get_secret_value(),
                aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
                region_name=settings.s3_region,
                config=Config(
                    connect_timeout=1,
                    read_timeout=1,
                    retries={"max_attempts": 0},
                    s3={"addressing_style": "path"},
                ),
            )
        ) as client:
            client.head_bucket(Bucket=settings.s3_bucket)

    with httpx.Client(timeout=1, follow_redirects=False, transport=transport) as http:

        def get(url, headers):
            # Streaming avoids downloading arbitrary health/discovery response bodies.
            with http.stream("GET", url, headers=headers) as response:
                response.raise_for_status()

        checks = [
            check("postgres", postgres, "Application database reachable."),
            check("redis", redis.ping, "Queue transport reachable; counts come from PostgreSQL."),
            check(
                "qdrant",
                lambda: get(
                    str(settings.qdrant_url).rstrip("/") + "/readyz",
                    {"api-key": settings.qdrant_api_key.get_secret_value()},
                ),
                "Vector service ready; index publication is checked separately.",
            ),
            check("storage", storage, "Private bucket accessible; no objects read or written."),
        ]
        # Passive cache reads only. Page polling and worker ticks never infer or warm models.
        checks.extend(cached_model_checks(settings))
    return checks


def run_system_health(settings: Settings, stopped) -> None:
    # Dedicated bounded clients: monitoring never holds a processing connection/lease.
    engine = create_engine(
        database_url(settings),
        hide_parameters=True,
        connect_args={"connect_timeout": 2},
        pool_size=1,
        max_overflow=0,
        pool_timeout=2,
    )
    sampler = ResourceSampler()
    try:
        with Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=1,
            socket_timeout=1,
            retry=Retry(NoBackoff(), 0),
        ) as client:
            while not stopped.is_set():
                started = time.monotonic()
                try:
                    timestamp = datetime.now(UTC)
                    resources = sampler.sample(settings.data_dir)
                    services = probe_services(settings, engine, client)
                    snapshot = HealthSnapshot(
                        collected_at=timestamp, resources=resources, services=services
                    )
                    client.set(HEALTH_KEY, snapshot.model_dump_json(), ex=HEALTH_TTL)
                    save_resource_sample(client, snapshot)
                except Exception:
                    logging.warning("System telemetry unavailable; processing policy unchanged.")
                stopped.wait(
                    max(
                        0,
                        settings.health_collection_interval_seconds - (time.monotonic() - started),
                    )
                )
    finally:
        engine.dispose()


def save_resource_sample(client, snapshot: HealthSnapshot) -> None:
    sample = ResourceSample(collected_at=snapshot.collected_at, resources=snapshot.resources)
    # Only worker-owned telemetry. Bounded memory/expiry; never an inference request.
    with client.pipeline(transaction=True) as batch:
        batch.lpush(RESOURCE_HISTORY_KEY, sample.model_dump_json())
        batch.ltrim(RESOURCE_HISTORY_KEY, 0, RESOURCE_HISTORY_LIMIT - 1)
        batch.expire(RESOURCE_HISTORY_KEY, RESOURCE_HISTORY_SECONDS)
        batch.execute()
