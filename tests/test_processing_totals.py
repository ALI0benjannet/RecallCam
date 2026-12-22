"""Queue lifecycle and revision-scoped retry accounting, with no model requests."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from test_durable_processing_metrics import history, observe_claim
from test_indexing_worker import Queue, enqueue, expire
from test_publication import make_claim

from recallcam_backend.services.indexing_jobs import retry_processing
from recallcam_backend.services.processing_metrics import aggregate_job
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import IndexingJob, JobAttempt, ProcessingMeasurement
from recallcam_shared.processing_metrics import AttemptHistory, StageHistory
from recallcam_shared.settings import Settings
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import claim_next
from recallcam_worker.indexing_outbox import reconcile_indexing

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def attempt(*, number=1, state="recorded", elapsed=10, cpu=4, wait=3, stages=()):
    return AttemptHistory(
        attempt_id=uuid4(),
        job_id=uuid4(),
        video_id=uuid4(),
        video_title="Fixture",
        camera_name="Fixture",
        attempt=number,
        status="failed",
        measurement_state=state,
        started_at=NOW,
        finished_at=NOW,
        elapsed_seconds=elapsed,
        worker_cpu_seconds=cpu,
        queue_wait_seconds=wait,
        max_sampled_worker_rss_bytes=1000 if elapsed is not None else None,
        stages=list(stages),
    )


def job(status="failed"):
    return SimpleNamespace(
        index_revision_id=uuid4(),
        status=status,
        created_at=NOW - timedelta(seconds=100),
        finished_at=NOW if status in ("failed", "succeeded") else None,
        queued_at=NOW - timedelta(seconds=2),
    )


def test_totals_sum_work_but_not_peaks_or_units_and_skipped_stages_add_no_time():
    first = attempt(
        stages=[
            StageHistory(
                name=StageName.PREPARE,
                status="succeeded",
                elapsed_seconds=5,
                worker_cpu_seconds=2,
                new_committed_units=100,
                unit="frames",
            )
        ]
    )
    second = attempt(
        number=2,
        elapsed=7,
        cpu=3,
        wait=2,
        stages=[
            StageHistory(name=StageName.PREPARE, status="skipped_completed"),
            StageHistory(name=StageName.PERCEPTION, status="failed", elapsed_seconds=6),
        ],
    )
    result = aggregate_job(job(), [first, second], NOW)
    assert result.measurement_state == "complete"  # Complete timing, failed processing.
    assert result.measured_processing_seconds == 17
    assert result.measured_worker_cpu_seconds == 7
    assert result.max_sampled_worker_rss_bytes == 1000
    assert result.queue_wait_seconds == 5 and result.queue_wait_measured_attempts == 2
    assert result.turnaround_seconds == 100  # Includes downtime, not processing work.
    assert result.stages[0].elapsed_seconds == 5 and result.stages[0].measured_attempts == 1
    assert result.stages[1].worker_cpu_seconds is None


@pytest.mark.parametrize("missing", ["incomplete", "unavailable"])
def test_missing_crash_samples_remain_partial_even_after_success(missing):
    prior = attempt(
        state=missing, elapsed=2 if missing == "incomplete" else None, cpu=None, wait=None
    )
    result = aggregate_job(job("succeeded"), [prior, attempt(number=2)], NOW)
    assert result.measurement_state == "partial"
    assert result.measured_processing_seconds == (12 if missing == "incomplete" else 10)
    assert result.queue_wait_measured_attempts == 1


def test_unknown_measurements_are_not_zero_and_pending_queue_is_separate():
    result = aggregate_job(
        job("queued"), [attempt(state="unavailable", elapsed=None, cpu=None, wait=None)], NOW
    )
    assert result.measurement_state == "unavailable"
    assert result.measured_processing_seconds is result.queue_wait_seconds is None
    assert result.pending_queue_wait_seconds == 2
    assert result.turnaround_seconds == 100
    result = aggregate_job(job("running"), [attempt(state="in_progress")], NOW)
    assert result.measurement_state == "in_progress" and result.pending_queue_wait_seconds is None


def test_admission_saves_database_queue_wait_in_attempt_and_worker_snapshot(database):
    queue = Queue()
    job_id = enqueue(database, queue)
    with database.begin() as session:
        session.get(IndexingJob, job_id).queued_at = text(
            "clock_timestamp() - interval '40 seconds'"
        )
    claim = claim_next(database, queue, "fixture", enabled=True)
    assert 40 <= claim.queue_wait_seconds < 45
    metrics, _, _ = observe_claim(database, claim)
    row = history(database).items[0]
    assert row.queue_wait_seconds == metrics.data["queue_wait_seconds"] == claim.queue_wait_seconds
    assert row.job_totals.queue_wait_seconds == claim.queue_wait_seconds
    assert row.job_totals.queue_wait_measured_attempts == 1


@pytest.mark.parametrize("marker", [None, "clock_timestamp() + interval '1 hour'"])
def test_legacy_or_clock_reversed_queue_markers_stay_unknown(database, marker):
    queue = Queue()
    job_id = enqueue(database, queue)
    with database.begin() as session:
        session.get(IndexingJob, job_id).queued_at = text(marker) if marker else None
    claim = claim_next(database, queue, "fixture", enabled=True)
    assert claim.queue_wait_seconds is None
    observe_claim(database, claim)
    assert history(database).items[0].job_totals.queue_wait_seconds is None


def test_lease_recovery_starts_a_new_queue_interval(database):
    queue = Queue()
    first = make_claim(database, queue)
    with database.begin() as session:
        session.get(IndexingJob, first.context.job_id).queued_at = text(
            "clock_timestamp() - interval '1 day'"
        )
    expire(database)
    assert claim_next(database, queue, "fixture", enabled=True) == "recovering"
    reconcile_indexing(database, queue)
    second = claim_next(database, queue, "fixture", enabled=True)
    assert second.attempt == 2 and 0 <= second.queue_wait_seconds < 10


def test_manual_retry_resets_only_new_queue_interval_and_is_idempotent(database, monkeypatch):
    queue = Queue()
    first = make_claim(database, queue)
    metrics, clock, _ = observe_claim(database, first)
    store = DurableCheckpoints(database, first, None)
    store.started(first.context, StageName.PREPARE)
    store.failed(first.context, StageName.PREPARE, RuntimeError("fixture"))
    clock[0] = 4
    metrics.emit("interrupted")
    monkeypatch.setattr("recallcam_backend.services.indexing_jobs.validate_source", lambda *a: None)
    principal = SimpleNamespace(role="administrator", user_id=None)
    with database() as session:
        result = retry_processing(
            session, first.context.job_id, principal, Settings(_env_file=None)
        )
        marker = result.queued_at
        result = retry_processing(
            session, first.context.job_id, principal, Settings(_env_file=None)
        )
        assert result.queued_at == marker
    reconcile_indexing(database, queue)
    second = claim_next(database, queue, "fixture", enabled=True)
    assert second.attempt == 2 and 0 <= second.queue_wait_seconds < 10
    observe_claim(database, second)
    totals = history(database).items[0].job_totals
    assert totals.attempt_count == 2 and totals.measured_processing_seconds == 4
    assert totals.queue_wait_seconds == first.queue_wait_seconds + second.queue_wait_seconds


def test_new_revision_totals_do_not_include_prior_processing_and_bad_reports(database):
    first = make_claim(database, Queue())
    metrics, clock, _ = observe_claim(database, first)
    store = DurableCheckpoints(database, first, None)
    store.started(first.context, StageName.PREPARE)
    store.failed(first.context, StageName.PREPARE, RuntimeError("fixture"))
    clock[0] = 9
    metrics.emit("interrupted")
    second = make_claim(database, Queue(), video_id=first.context.video_id)
    observe_claim(database, second)
    rows = history(database).items
    assert rows[0].job_totals.attempt_count == rows[1].job_totals.attempt_count == 1
    assert rows[0].job_totals.measured_processing_seconds == 0
    assert rows[1].job_totals.measured_processing_seconds == 9
    with database.begin() as session:
        entry = session.scalar(select(JobAttempt).where(JobAttempt.job_id == second.context.job_id))
        session.get(ProcessingMeasurement, entry.attempt_id).report = {"foreign": "private"}
    rows = history(database).items
    assert rows[0].job_totals.measurement_state == "unavailable"
    assert rows[0].job_totals.measured_processing_seconds is None
    # Admission time survives a missing/damaged best-effort measurement report.
    assert rows[0].job_totals.queue_wait_measured_attempts == 1
