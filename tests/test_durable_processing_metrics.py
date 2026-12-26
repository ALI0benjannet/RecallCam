"""P17 durable history on isolated PostgreSQL, synthetic handlers, no model requests."""

import asyncio
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_indexing_worker import Queue, expire, save
from test_publication import make_claim

from recallcam_backend.main import create_app
from recallcam_backend.security import TokenService
from recallcam_backend.services.processing_metrics import read_processing_history
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import (
    JobAttempt,
    ProcessingMeasurement,
    User,
    Video,
)
from recallcam_shared.inference.measurements import measure_call
from recallcam_shared.processing_metrics import AttemptMeasurement, ModelCallTotals
from recallcam_shared.recording_deletion import mark_for_deletion
from recallcam_shared.settings import Settings
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import claim_next
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.indexing_service import consume_once
from recallcam_worker.metric_store import MetricStore
from recallcam_worker.metrics import MeasuredCheckpoints, ProcessingMetrics
from recallcam_worker.pipeline import Stage


def observe_claim(database, claim, *, interval=5):
    now = [0.0]
    sink = MetricStore(database, claim)
    metrics = ProcessingMetrics(
        claim.context,
        claim.attempt,
        claim.settings,
        sink=sink,
        clock=lambda: now[0],
        cpu=lambda: now[0] / 2,
        rss=lambda: 1024,
        write_interval_seconds=interval,
        queue_wait_seconds=claim.queue_wait_seconds,
    )
    return metrics, now, sink


def history(database, **kwargs):
    with database() as session:
        return read_processing_history(
            session, page=kwargs.get("page", 1), page_size=kwargs.get("page_size", 10)
        )


def test_model_calls_survive_retry_totals_and_old_reports_remain_unknown(database):
    queue = Queue()
    first = make_claim(database, queue)
    metrics, now, _ = observe_claim(database, first)
    metrics.begin(StageName.CAPTIONS)
    metrics.model_called(
        ModelCallTotals(
            role="vlm", requests=1, failures=1, elapsed_seconds=2, max_latency_seconds=2
        )
    )
    now[0] = 6
    metrics.persist(True)
    metrics.persist(True)  # Repeated snapshots never double-count requests.
    expire(database)
    assert claim_next(database, queue, "recover", enabled=True) == "recovering"
    reconcile_indexing(database, queue)
    second = claim_next(database, queue, "new", enabled=True)
    current, clock, _ = observe_claim(database, second)
    current.begin(StageName.CAPTIONS)
    current.model_called(
        ModelCallTotals(
            role="vlm",
            requests=1,
            elapsed_seconds=3,
            max_latency_seconds=3,
            input_tokens=12,
            output_tokens=4,
            input_usage_requests=1,
            output_usage_requests=1,
        )
    )
    clock[0] = 6
    current.persist(True)
    for page in (1, 2):
        total = history(database, page=page, page_size=1).items[0].job_totals
        assert total.measurement_state == "partial"
        assert total.model_call_measured_attempts == 2
        calls = total.model_calls[0]
        assert calls.requests == 2 and calls.failures == 1 and calls.elapsed_seconds == 5
        assert calls.input_tokens == 12 and calls.input_usage_requests == 1
    with database.begin() as session:
        saved = session.scalar(
            select(ProcessingMeasurement).join(JobAttempt).where(JobAttempt.attempt == 1)
        )
        report = dict(saved.report)
        report.pop("model_calls")
        for stage in report["stages"].values():
            stage.pop("model_calls", None)
        saved.report = report
    result = history(database)
    assert result.items[1].model_calls is None
    assert result.items[0].job_totals.model_call_measured_attempts == 1
    assert result.activity.attempts_started == 2 and result.activity.retry_attempts_started == 1


def test_snapshots_survive_new_sessions_and_throttle_batches_without_double_counting(database):
    claim = make_claim(database, Queue())
    metrics, now, _ = observe_claim(database, claim)
    writer = MeasuredCheckpoints(DurableCheckpoints(database, claim, None), metrics).started(
        claim.context, StageName.PREPARE
    )
    now[0] = 1
    save(writer, total=2)
    # Batch accepted, but persistence is bounded by the configured interval.
    assert history(database).items[0].stages[0].new_committed_units == 0
    now[0] = 6
    save(writer, index=1, total=2)
    save(writer, index=1, total=2)
    row = history(database).items[0]
    assert row.measurement_state == "in_progress"
    assert row.stages[0].new_committed_units == row.stages[0].committed_batches == 2
    assert row.stages[0].new_committed_units_per_second == pytest.approx(2 / 6)
    assert row.elapsed_seconds == 6 and row.max_sampled_worker_rss_bytes == 1024
    assert row.models["vlm_model"].model_id == claim.settings.vlm_model.model_id
    with database() as session:
        assert session.query(ProcessingMeasurement).count() == 1


def test_boundary_and_final_writes_are_forced_and_failed_attempt_remains_failed(database):
    claim = make_claim(database, Queue())
    metrics, now, _ = observe_claim(database, claim, interval=60)
    measured = MeasuredCheckpoints(DurableCheckpoints(database, claim, None), metrics)
    writer = measured.started(claim.context, StageName.PREPARE)
    now[0] = 1
    save(writer)
    measured.completed(claim.context, StageName.PREPARE, None)
    assert history(database).items[0].stages[0].new_committed_units == 1
    measured.started(claim.context, StageName.PERCEPTION)
    now[0] = 2
    measured.failed(claim.context, StageName.PERCEPTION, RuntimeError("private-token-and-url"))
    metrics.emit("interrupted")
    row = history(database).items[0]
    assert row.status == "failed" and row.measurement_state == "recorded"
    assert row.stages[0].status == "succeeded" and row.stages[1].status == "failed"
    assert "private-token" not in row.model_dump_json()


def test_crash_expiry_resume_and_pagination_keep_attempts_separate(database):
    queue = Queue()
    first = make_claim(database, queue)
    metrics, now, stale_sink = observe_claim(database, first)
    writer = MeasuredCheckpoints(DurableCheckpoints(database, first, None), metrics).started(
        first.context, StageName.PREPARE
    )
    now[0] = 6
    save(writer, total=2)
    expire(database)
    assert history(database).items[0].measurement_state == "incomplete"
    assert claim_next(database, queue, "recovery", enabled=True) == "recovering"
    reconcile_indexing(database, queue)
    second = claim_next(database, queue, "next", enabled=True)
    resumed, clock, _ = observe_claim(database, second)
    writer = MeasuredCheckpoints(DurableCheckpoints(database, second, None), resumed).started(
        second.context, StageName.PREPARE
    )
    clock[0] = 6
    save(writer, index=1, total=2)
    # Late progress from the expired claim cannot overwrite the saved sample.
    now[0] = 100
    stale_sink(metrics.finish("running"))
    rows = history(database).items
    assert [row.attempt for row in rows] == [2, 1]
    assert rows[0].stages[0].resumed and rows[0].stages[0].new_committed_units == 1
    assert rows[1].elapsed_seconds == 6 and rows[1].measurement_state == "incomplete"
    totals = rows[0].job_totals
    assert totals.attempt_count == totals.measured_attempt_count == 2
    assert totals.measurement_state == "partial"
    assert totals.measured_processing_seconds == 12
    assert totals.measured_worker_cpu_seconds == 6
    assert totals.max_sampled_worker_rss_bytes == 1024  # Peak, not a sum.
    assert totals.stages[0].elapsed_seconds == 12
    for page in (1, 2):
        paged = history(database, page=page, page_size=1).items[0].job_totals
        assert paged.model_dump(exclude={"turnaround_seconds"}) == totals.model_dump(
            exclude={"turnaround_seconds"}
        )
    assert history(database, page=2, page_size=1).items[0].attempt == 1
    assert history(database, page=3, page_size=1).items == []


@pytest.mark.parametrize("change", ["job_id", "attempt", "unknown", "success", "older"])
def test_foreign_invalid_premature_success_and_older_reports_cannot_replace_sample(
    database, change
):
    claim = make_claim(database, Queue())
    metrics, now, sink = observe_claim(database, claim)
    now[0] = 10
    report = metrics.finish("running")
    sink(report)
    if change == "job_id":
        report["job_id"] = str(uuid4())
    if change == "attempt":
        report["attempt"] += 1
    if change == "unknown":
        report["raw_error"] = "private"
    if change == "success":
        report["status"] = "succeeded"
    if change == "older":
        report["elapsed_seconds"] = 1
    if change in ("job_id", "attempt", "unknown"):
        with pytest.raises(ValueError):
            sink(report)
    else:
        sink(report)
    assert history(database).items[0].elapsed_seconds == 10
    assert history(database).items[0].status == "running"


def test_missing_malformed_and_wrong_scope_reports_are_unavailable(database):
    claim = make_claim(database, Queue())
    assert history(database).items[0].measurement_state == "unavailable"
    metrics, _, _ = observe_claim(database, claim)
    for invalid in (
        {"raw_error": "private"},
        metrics.finish("running") | {"video_id": str(uuid4())},
    ):
        with database.begin() as session:
            session.scalar(select(ProcessingMeasurement)).report = invalid
        row = history(database).items[0]
        assert row.measurement_state == "unavailable" and row.elapsed_seconds is None
        assert row.models == {} and row.stages == []


def test_deletion_hides_metrics_then_database_cascade_removes_them(database):
    claim = make_claim(database, Queue())
    metrics, _, sink = observe_claim(database, claim)
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id, with_for_update=True)
        mark_for_deletion(session, video, actor_id=None)
    sink(metrics.finish("running"))
    assert history(database).total == 0
    with database.begin() as session:
        session.delete(session.get(Video, claim.context.video_id))
    sink(metrics.finish("running"))
    with database() as session:
        assert session.query(ProcessingMeasurement).count() == 0


@pytest.mark.parametrize("broken_store", [False, True])
def test_consumer_saves_terminal_success_and_observation_failure_cannot_block_it(
    database, caplog, monkeypatch, broken_store
):
    queue = Queue()
    from test_indexing_worker import enqueue

    enqueue(database, queue)
    if broken_store:
        monkeypatch.setattr(
            "recallcam_worker.indexing_service.MetricStore",
            lambda *_: Mock(side_effect=RuntimeError("secret-provider-url")),
        )

    def run(ctx, writer):
        if writer.stage == StageName.CAPTIONS:
            with measure_call("vlm") as measured:
                measured.usage({"usage": {"prompt_tokens": 8, "completion_tokens": 3}})
                measured.succeeded = True
        save(writer)

    def final(ctx, writer):
        from test_publication import validation

        # The synthetic publisher is supplied explicitly; no live index is activated.
        save(writer)
        from types import SimpleNamespace

        return validation(SimpleNamespace(context=ctx))

    stages = tuple(
        Stage(stage, final if stage == StageName.FINALIZE else run) for stage in StageName
    )
    assert (
        consume_once(database, queue, "test", stages=stages, publish=lambda *args: True) == "idle"
    )
    with database() as session:
        assert session.scalar(select(JobAttempt)).status == "succeeded"
    if not broken_store:
        item = history(database).items[0]
        assert item.measurement_state == "recorded"
        assert len(item.stages) == 7 and all(stage.status == "succeeded" for stage in item.stages)
        assert [stage.name for stage in item.stages] == list(StageName)
        assert item.model_calls[0].requests == 1 and item.model_calls[0].input_tokens == 8
        assert item.stages[3].model_calls[0].output_tokens == 3
        assert item.job_totals.model_call_measured_attempts == 1
        # A manual/query call outside consume_once cannot leak into the last job.
        with measure_call("vlm"):
            pass
        assert history(database).items[0].model_calls[0].requests == 1
    assert "secret-provider-url" not in caplog.text


def test_history_endpoint_permissions_names_bounds_and_no_secrets(database):
    claim = make_claim(database, Queue())
    observe_claim(database, claim)
    settings = Settings(
        _env_file=None, jwt_signing_key=SecretStr("metrics-test-key-with-at-least-32-bytes")
    )
    tokens = TokenService(settings)
    app = create_app(settings)
    app.state.session_factory, app.state.tokens = database, tokens
    credentials = {}
    with database() as session:
        for role in ("administrator", "supervisor", "operator"):
            user = User(
                email=f"{uuid4()}@metrics.test",
                display_name=role,
                role=role,
                password_hash="unused",
            )
            session.add(user)
            session.flush()
            credentials[role] = tokens.create(user)[0]
        session.commit()

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = "/api/services/processing-metrics"
            assert (await client.get(path)).status_code == 401
            for role in ("supervisor", "operator"):
                assert (
                    await client.get(path, headers={"Authorization": "Bearer " + credentials[role]})
                ).status_code == 403
            headers = {"Authorization": "Bearer " + credentials["administrator"]}
            response = await client.get(path, headers=headers)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            item = response.json()["items"][0]
            assert item["video_title"] == "Test" and item["camera_name"]
            assert "claim_token" not in response.text and "source_key" not in response.text
            assert "config_snapshot" not in response.text and "worker_id" not in response.text
            assert (await client.get(path + "?page=0", headers=headers)).status_code == 422
            assert (await client.get(path + "?page_size=101", headers=headers)).status_code == 422

    asyncio.run(exercise())


def test_metrics_report_shape_rejects_nonfinite_values_and_extra_payload(database):
    claim = make_claim(database, Queue())
    metrics, _, _ = observe_claim(database, claim)
    report = metrics.finish("running")
    report["elapsed_seconds"] = float("nan")
    with pytest.raises(ValueError):
        AttemptMeasurement.model_validate(report)
