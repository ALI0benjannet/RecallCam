"""Explicit deployment verification command. Never called from a web request or scheduler."""

import argparse
import json
import subprocess
import time
from contextlib import closing
from datetime import UTC, datetime
from uuid import uuid4

import boto3
import httpx
from alembic.config import Config
from alembic.script import ScriptDirectory
from botocore.config import Config as S3Config
from redis import Redis
from sqlalchemy import text

from recallcam_shared.database.connection import create_database_engine
from recallcam_shared.monitoring import INDEXING_HEARTBEAT_KEY, WORKER_HEARTBEAT_KEY
from recallcam_shared.settings import Settings
from recallcam_shared.system_health import HEALTH_KEY, HealthSnapshot


class CheckFailed(Exception):
    """Contains only the failed check name, never provider exceptions or credentials."""


def storage_probe(client, bucket: str) -> None:
    key = f"deployment-checks/{uuid4()}.txt"
    body = b"RecallCam deployment check"
    try:
        client.put_object(Bucket=bucket, Key=key, Body=body)
        response = client.get_object(Bucket=bucket, Key=key)
        with closing(response["Body"]) as stream:
            if stream.read() != body:
                raise CheckFailed("Object storage round trip")
    finally:
        client.delete_object(Bucket=bucket, Key=key)


def checks(settings: Settings, *, frontend_url: str, roundtrip: bool):
    """Yield bounded checks. Does not perform inference or change application records."""
    engine = create_database_engine(settings)

    def database():
        try:
            with engine.connect() as connection:
                revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
            if revision != ScriptDirectory.from_config(Config("alembic.ini")).get_current_head():
                raise CheckFailed("Database migration")
        finally:
            engine.dispose()

    yield "Database migration", database

    def worker():
        with Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=2,
            socket_timeout=2,
            decode_responses=True,
        ) as client:
            client.ping()
            media = json.loads(client.get(WORKER_HEARTBEAT_KEY) or "{}")
            indexing = client.get(INDEXING_HEARTBEAT_KEY)
            if media.get("mode") != "media" or indexing not in (
                "idle",
                "running",
                "waiting_for_stages",
                "waiting_for_configuration",
                "waiting_for_dispatch",
                "recovering",
                "invalid_inputs",
                "interrupted",
            ):
                raise CheckFailed("Redis and worker presence")

    yield "Redis and worker presence", worker

    def telemetry():
        with Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
        ) as client:
            payload = client.get(HEALTH_KEY)
        snapshot = HealthSnapshot.model_validate_json(payload or "{}")
        age = (datetime.now(UTC) - snapshot.collected_at).total_seconds()
        core = {
            item.name: item.status for item in snapshot.services if item.name not in {"vlm", "llm"}
        }
        if not -5 <= age <= settings.health_collection_interval_seconds * 3 or core != {
            "postgres": "healthy",
            "redis": "healthy",
            "qdrant": "healthy",
            "storage": "healthy",
        }:
            raise CheckFailed("Worker telemetry")

    yield "Worker telemetry", telemetry

    def qdrant():
        headers = {"api-key": settings.qdrant_api_key.get_secret_value()}
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            client.get(
                str(settings.qdrant_url).rstrip("/") + "/readyz", headers=headers
            ).raise_for_status()

    yield "Qdrant readiness", qdrant

    def storage():
        with closing(
            boto3.client(
                "s3",
                endpoint_url=str(settings.s3_endpoint_url),
                aws_access_key_id=settings.s3_access_key_id.get_secret_value(),
                aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
                region_name=settings.s3_region,
                config=S3Config(
                    connect_timeout=3,
                    read_timeout=5,
                    retries={"max_attempts": 0},
                    s3={"addressing_style": "path"},
                ),
            )
        ) as client:
            client.head_bucket(Bucket=settings.s3_bucket)
            if roundtrip:
                storage_probe(client, settings.s3_bucket)

    yield "Private storage bucket" + (" and round trip" if roundtrip else ""), storage

    def frontend():
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            client.get(frontend_url.rstrip("/") + "/login").raise_for_status()
            response = client.get(frontend_url.rstrip("/") + "/health/live")
            response.raise_for_status()
            if response.json() != {"status": "ok", "service": "recallcam-backend"}:
                raise CheckFailed("Frontend and backend proxy")
            response = client.get(frontend_url.rstrip("/") + "/api/auth/me")
            if response.status_code != 401:
                raise CheckFailed("Authenticated API proxy")

    yield "Frontend and authenticated backend proxy", frontend

    def ffmpeg():
        for executable in (settings.ffmpeg_binary, settings.ffprobe_binary):
            subprocess.run([executable, "-version"], check=True, capture_output=True, timeout=5)

    yield "FFmpeg and FFprobe", ffmpeg


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-url", default="http://front:3000")
    parser.add_argument(
        "--timeout", type=int, default=120, choices=range(1, 601), metavar="SECONDS"
    )
    parser.add_argument(
        "--storage-roundtrip",
        action="store_true",
        help="Write, read and delete a unique tiny probe object.",
    )
    args = parser.parse_args()
    pending = dict(
        checks(Settings(), frontend_url=args.frontend_url, roundtrip=args.storage_roundtrip)
    )
    deadline = time.monotonic() + args.timeout
    while pending:
        for name, check in list(pending.items()):
            try:
                check()
            except Exception:
                # SDK exceptions and endpoints can contain credentials.
                continue
            print(f"PASS {name}", flush=True)
            del pending[name]
        if not pending:
            print("Deployment checks passed. Model inference and indexing are unverified.")
            return 0
        if time.monotonic() >= deadline:
            for name in pending:
                print(f"FAIL {name}", flush=True)
            return 1
        time.sleep(2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
