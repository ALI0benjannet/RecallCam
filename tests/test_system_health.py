"""Resource scope, redaction, freshness and authenticated durable health views."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from redis.exceptions import ConnectionError

from recallcam_backend.routes import services
from recallcam_shared.settings import Settings
from recallcam_shared.system_health import HealthSnapshot, Resources, ResourceSample, ServiceCheck
from recallcam_worker import system_health as worker


def test_cgroup_samples_are_normalized_and_first_sample_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(worker.os, "sched_getaffinity", lambda _: {0, 1, 2, 3}, raising=False)
    (tmp_path / "cpu.stat").write_text("usage_usec 1000000\n")
    (tmp_path / "cpu.max").write_text("200000 100000\n")
    (tmp_path / "memory.current").write_text("1024\n")
    (tmp_path / "memory.max").write_text("4096\n")
    now = [1.0]
    sampler = worker.ResourceSampler(tmp_path, clock=lambda: now[0])
    first = sampler.sample(tmp_path)
    assert first.container_cpu_percent is None
    assert first.container_memory_bytes == 1024
    assert first.container_memory_limit_bytes == 4096
    assert first.scratch_total_bytes > 0
    now[0] = 3
    (tmp_path / "cpu.stat").write_text("usage_usec 3000000\n")
    assert sampler.sample(tmp_path).container_cpu_percent == 50
    (tmp_path / "cpu.stat").write_text("usage_usec 0\n")
    assert sampler.sample(tmp_path).container_cpu_percent is None
    (tmp_path / "memory.max").write_text("max\n")
    assert sampler.sample(tmp_path).container_memory_limit_bytes is None


def test_missing_counters_and_scratch_remain_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "worker_rss_bytes", lambda: None)
    resources = worker.ResourceSampler(tmp_path / "missing").sample(tmp_path / "missing")
    assert all(value is None for value in resources.model_dump().values())


def test_periodic_probes_never_contact_models_even_with_legacy_flags(monkeypatch):
    settings = Settings(
        _env_file=None,
        s3_access_key_id="id",
        s3_secret_access_key="private",
        health_model_probes_enabled=False,
        vlm_api_style="lmstudio-native",
        vlm_base_url="http://models.invalid",
        llm_api_style="openai-compatible",
    )
    monkeypatch.setattr(
        worker,
        "cached_model_checks",
        lambda _: [
            ServiceCheck(name=name, status="not_checked", message="Not checked.")
            for name in ("vlm", "llm")
        ],
    )
    storage = Mock()
    storage.head_bucket.side_effect = RuntimeError("secret URL and private credentials")
    sdk = Mock(return_value=storage)
    monkeypatch.setattr(worker.boto3, "client", sdk)
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    engine = SimpleNamespace(connect=lambda: connection)
    redis = Mock()
    calls = []

    def route(request):
        calls.append(request)
        return httpx.Response(200)

    transport = httpx.MockTransport(route)
    checks = worker.probe_services(settings, engine, redis, transport=transport)
    assert [str(req.url) for req in calls] == [str(settings.qdrant_url).rstrip("/") + "/readyz"]
    assert checks[3].status == "unhealthy"
    assert checks[4].status == checks[5].status == "not_checked"
    assert "secret" not in json.dumps([c.model_dump() for c in checks])
    assert sdk.call_args.kwargs["config"].retries["max_attempts"] == 0
    assert sdk.call_args.kwargs["config"].read_timeout == 1
    storage.head_bucket.assert_called_once_with(Bucket="recallcam")
    storage.close.assert_called_once()
    settings.health_model_probes_enabled = True
    settings.llm_model_id = "text-model"
    settings.llm_base_url = "http://models.invalid/v1"
    calls.clear()
    checks = worker.probe_services(settings, engine, redis, transport=transport)
    assert [req.url.path for req in calls] == ["/readyz"]
    assert all(req.method == "GET" and not req.content for req in calls)
    assert checks[-1].status == "not_checked"


@pytest.mark.parametrize(
    "age,state", [(0, "fresh"), (31, "stale"), (121, "stale"), (-10, "unavailable")]
)
def test_snapshot_freshness_and_clock_skew(monkeypatch, age, state):
    now = datetime.now(UTC)
    snapshot = HealthSnapshot(
        collected_at=now - timedelta(seconds=age), resources=Resources(), services=[]
    )
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.get.return_value = snapshot.model_dump_json()
    monkeypatch.setattr(services.Redis, "from_url", lambda *_args, **_kw: client)
    assert services.read_snapshot(Settings(_env_file=None), now)["state"] == state


@pytest.mark.parametrize("payload", [None, "{}", "broken", "x" * 65537, '{"version":2}'])
def test_absent_or_invalid_telemetry_is_unavailable(monkeypatch, payload):
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.get.return_value = payload
    monkeypatch.setattr(services.Redis, "from_url", lambda *_args, **_kw: client)
    state = services.read_snapshot(Settings(_env_file=None), datetime.now(UTC))
    assert state == {"state": "unavailable", "age_seconds": None, "snapshot": None}
    client.get.side_effect = ConnectionError("redis://secret")
    assert services.read_snapshot(Settings(_env_file=None), datetime.now(UTC)) == state


def test_worker_collector_publishes_typed_snapshot_with_expiry_and_disposes(monkeypatch):
    engine, client, stopped = Mock(), Mock(), Mock()
    stopped.is_set.side_effect = [False, True]
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(worker, "create_engine", lambda *_args, **_kw: engine)
    monkeypatch.setattr(worker.Redis, "from_url", lambda *_args, **_kw: client)
    monkeypatch.setattr(worker, "probe_services", lambda *_, **__: [])
    worker.run_system_health(Settings(_env_file=None), stopped)
    args, kw = client.set.call_args
    assert args[0] == worker.HEALTH_KEY and kw["ex"] == worker.HEALTH_TTL
    assert HealthSnapshot.model_validate_json(args[1]).version == 1
    engine.dispose.assert_called_once()
    assert 0 < stopped.wait.call_args.args[0] <= 10


def test_resource_history_rejects_old_future_naive_and_malformed_samples(monkeypatch):
    now = datetime.now(UTC)

    def sample(seconds):
        return ResourceSample(
            collected_at=now - timedelta(seconds=seconds),
            resources=Resources(container_cpu_percent=0),
        ).model_dump_json()

    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.lrange.return_value = [
        sample(20),
        sample(10),
        sample(20),
        sample(3601),
        sample(-1),
        "{}",
        "x" * 2049,
        ResourceSample(collected_at=datetime(2026, 1, 1), resources=Resources()).model_dump_json(),
    ]
    monkeypatch.setattr(services.Redis, "from_url", lambda *a, **kw: client)
    response = services.read_resource_history(Settings(_env_file=None), now)
    assert response["state"] == "available"
    result = response["samples"]
    assert [r.collected_at for r in result] == [
        now - timedelta(seconds=20),
        now - timedelta(seconds=10),
    ]
    assert result[0].resources.container_cpu_percent == 0
    client.lrange.side_effect = ConnectionError("secret")
    assert services.read_resource_history(Settings(_env_file=None), now) == {
        "state": "unavailable",
        "samples": [],
    }


def test_real_resource_history_is_bounded_expiring_and_read_only(monkeypatch):
    from redis import Redis

    url = os.environ.get("RECALLCAM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set RECALLCAM_TEST_REDIS_URL to a disposable Redis instance.")
    key = f"test-resource-history:{uuid4()}"
    monkeypatch.setattr(worker, "RESOURCE_HISTORY_KEY", key)
    monkeypatch.setattr(worker, "RESOURCE_HISTORY_LIMIT", 3)
    monkeypatch.setattr(services, "RESOURCE_HISTORY_KEY", key)
    now = datetime.now(UTC)
    with Redis.from_url(url) as client:
        try:
            for age in (40, 30, 20, 10):
                worker.save_resource_sample(
                    client,
                    HealthSnapshot(
                        collected_at=now - timedelta(seconds=age),
                        resources=Resources(container_memory_bytes=12),
                        services=[],
                    ),
                )
            assert client.llen(key) == 3 and 0 < client.ttl(key) <= 3600
            before = client.lrange(key, 0, -1)
            result = services.read_resource_history(Settings(_env_file=None, redis_url=url), now)[
                "samples"
            ]
            assert len(result) == 3 and result[0].collected_at == now - timedelta(seconds=30)
            assert client.lrange(key, 0, -1) == before
        finally:
            client.delete(key)


def test_health_http_permissions_and_durable_counts_with_redis_down(database, monkeypatch):
    from recallcam_backend.main import create_app
    from recallcam_backend.security import TokenService
    from recallcam_shared.database.models import Camera, IndexingJob, JobStage, User, Video

    settings = Settings(
        _env_file=None, jwt_signing_key=SecretStr("health-tests-signing-key-32-bytes-minimum")
    )
    tokens = TokenService(settings)
    app = create_app(settings)
    app.state.session_factory, app.state.tokens = database, tokens
    admin_tokens = {}
    with database() as session:
        for role in ("administrator", "supervisor", "operator"):
            user = User(
                email=f"{uuid4()}@test.invalid",
                display_name=role,
                role=role,
                password_hash="fixture",
            )
            session.add(user)
            session.flush()
            admin_tokens[role] = tokens.create(user)[0]
        camera = Camera(name="Health test camera", timezone="UTC")
        session.add(camera)
        session.flush()
        video = Video(
            camera_id=camera.camera_id,
            title="Health fixture recording",
            original_filename="fake.mp4",
            content_type="video/mp4",
            expected_byte_size=1024,
            source_bucket="fixture",
            recording_start=datetime.now(UTC),
            recording_timezone="UTC",
        )
        session.add(video)
        session.flush()
        job = IndexingJob(
            video_id=video.video_id,
            config_revision="fixture",
            config_snapshot={},
            source_sha256="a" * 64,
            status="queued",
        )
        session.add(job)
        session.commit()
        job_id = job.job_id
    monkeypatch.setattr(services.Redis, "from_url", Mock(side_effect=ConnectionError("secret")))
    monkeypatch.setattr(services, "read_consumer", lambda _: "unknown")
    observed = {
        name: {
            "connected": None,
            "loaded": None,
            "phase": "unknown",
            "warmed_at": None,
            "checked_at": None,
            "message": "Not checked.",
        }
        for name in ("vlm", "llm")
    }
    monkeypatch.setattr(services, "read_observation", lambda _, name: observed[name])

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = "/api/services/metrics"
            assert (await client.get(path)).status_code == 401
            for role in ("operator", "supervisor"):
                assert (
                    await client.get(
                        path, headers={"Authorization": "Bearer " + admin_tokens[role]}
                    )
                ).status_code == 403
            headers = {"Authorization": "Bearer " + admin_tokens["administrator"]}
            status = await client.get("/api/services/status", headers=headers)
            assert status.status_code == 200
            assert status.json()["vlm"]["phase"] == "unknown"
            assert status.json()["llm"]["connected"] is None
            assert "secret" not in status.text
            response = await client.get(path, headers=headers)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            body = response.json()
            assert body["telemetry"]["state"] == "unavailable"
            assert body["jobs"]["indexing"]["queued"] >= 1
            assert body["consumer"] == "unknown"
            assert "secret" not in response.text and "config_snapshot" not in response.text
            with database() as session:
                job = session.get(IndexingJob, job_id)
                job.status, job.current_stage = "running", "prepare"
                session.add(
                    JobStage(
                        job_id=job_id,
                        stage="prepare",
                        position=0,
                        processed_units=3,
                        total_units=10,
                        unit="frames",
                    )
                )
                session.commit()
            body = (await client.get(path, headers=headers)).json()
            active = next(row for row in body["active_jobs"] if row["job_id"] == str(job_id))
            assert active["title"] == "Health fixture recording"
            assert active["processed_units"] == 3 and active["total_units"] == 10

            snapshot = HealthSnapshot(
                collected_at=datetime.now(UTC),
                resources=Resources(),
                services=[
                    ServiceCheck(
                        name="vlm",
                        status="healthy",
                        connected=True,
                        loaded=True,
                        phase="loaded",
                        message="Model loaded.",
                    ),
                    ServiceCheck(
                        name="llm",
                        status="healthy",
                        connected=True,
                        phase="reachable",
                        message="Server reachable.",
                    ),
                ],
            )
            monkeypatch.setattr(
                services,
                "read_snapshot",
                lambda *_: {"state": "fresh", "age_seconds": 0, "snapshot": snapshot},
            )
            observed["vlm"].update(connected=True, loaded=True, phase="ready")
            observed["llm"].update(connected=True, phase="ready")
            public_headers = {"Authorization": "Bearer " + admin_tokens["operator"]}
            current = await client.get("/api/services/status", headers=public_headers)
            assert current.status_code == 200
            assert current.json()["vlm"]["loaded"] is True
            assert current.json()["llm"]["phase"] == "ready"
            assert current.headers["cache-control"] == "no-store"
            monkeypatch.setattr(
                services,
                "read_snapshot",
                lambda *_: {"state": "stale", "age_seconds": 60, "snapshot": snapshot},
            )
            stale = (await client.get("/api/services/status", headers=public_headers)).json()
            assert stale["vlm"]["phase"] == "ready" and stale["vlm"]["connected"] is True

    asyncio.run(exercise())
