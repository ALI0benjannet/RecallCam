"""P17 synthetic stage accounting; not model throughput or real pipeline benchmarks."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_indexing_worker import Queue, expire, save
from test_pipeline import RecordingCheckpoints
from test_pipeline import context as pipeline_context
from test_preparation import config
from test_publication import make_claim

from recallcam_shared.contracts.jobs import StageName
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import claim_next
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.indexing_service import consume_once
from recallcam_worker.metrics import MeasuredCheckpoints, ProcessingMetrics
from recallcam_worker.pipeline import Stage, run_pipeline


@pytest.fixture
def context():
    return pipeline_context.__wrapped__()


def recorder(ctx, rss=lambda: 1024):
    now = [0.0]
    return (
        ProcessingMetrics(ctx, 2, config(), clock=lambda: now[0], cpu=lambda: now[0] / 2, rss=rss),
        now,
    )


class Writer:
    checkpoint = None
    processed_units = 0

    def save(self, index, manifest, **kw):
        self.checkpoint = SimpleNamespace(batch_index=index)
        self.processed_units = kw["processed"]


class Checkpoints(RecordingCheckpoints):
    def __init__(self, writer):
        super().__init__()
        self.writer = writer

    def started(self, ctx, stage):
        super().started(ctx, stage)
        return self.writer


def test_new_units_replays_elapsed_and_resume_are_distinguished(context):
    metrics, now = recorder(context)
    writer = Writer()
    writer.checkpoint, writer.processed_units = SimpleNamespace(batch_index=1), 100
    measured = MeasuredCheckpoints(Checkpoints(writer), metrics)
    batch = measured.started(context, StageName.PREPARE)
    batch.save(1, None, processed=100, total=130, unit="frames")
    now[0] = 2
    batch.save(2, None, processed=130, total=130, unit="frames")
    batch.save(2, None, processed=130, total=130, unit="frames")
    now[0] = 5
    measured.completed(context, StageName.PREPARE, None)
    report = metrics.finish("succeeded")
    stage = report["stages"]["prepare"]
    assert stage["resumed"] is True and stage["committed_batches"] == 1
    assert stage["new_committed_units"] == 30 and stage["new_committed_units_per_second"] == 6
    assert stage["elapsed_seconds"] == 5 and stage["worker_cpu_seconds"] == 2.5
    assert stage["max_sampled_worker_rss_bytes"] == 1024
    assert report["attempt"] == 2 and report["queue_wait_seconds"] is None
    assert "source" not in report and "claim_token" not in report
    assert report["settings"]["vlm_model"]["model_id"]


def test_resume_without_counter_is_unknown_not_invented(context):
    metrics, _ = recorder(context)
    writer = SimpleNamespace(checkpoint=SimpleNamespace(batch_index=4))
    metrics.begin(StageName.PREPARE, writer)
    metrics.saved(StageName.PREPARE, 5, 600, "frames")
    metrics.end(StageName.PREPARE, "succeeded")
    result = metrics.finish("succeeded")["stages"]["prepare"]
    assert result["new_committed_units"] is None
    assert result["new_committed_units_per_second"] is None


def test_failure_skips_completed_stages_and_never_emits_error_details(context):
    metrics, now = recorder(context)
    store = Checkpoints(Writer())
    store.done.add(store.key(context, StageName.PREPARE))

    def fail(ctx, writer):
        now[0] = 4
        raise ValueError("secret-private-provider-url")

    with pytest.raises(ValueError, match="secret"):
        run_pipeline(
            context,
            MeasuredCheckpoints(store, metrics),
            [Stage(StageName.PREPARE, lambda *a: None), Stage(StageName.PERCEPTION, fail)],
        )
    result = metrics.finish("interrupted")
    assert result["stages"]["prepare"] == {"status": "skipped_completed"}
    assert result["stages"]["perception"]["status"] == "failed"
    assert "secret" not in json.dumps(result)


def test_failed_commits_add_no_units_and_monitoring_cannot_change_outcome(context):
    metrics, _ = recorder(context, rss=Mock(side_effect=OSError("private")))
    store = Checkpoints(Writer())
    measured = MeasuredCheckpoints(store, metrics)
    writer = measured.started(context, StageName.PREPARE)
    store.writer.save = Mock(side_effect=RuntimeError("database unavailable"))
    with pytest.raises(RuntimeError):
        writer.save(0, None, processed=10, total=10, unit="frames")
    assert metrics.stages["prepare"]["data"]["new_committed_units"] == 0
    assert metrics.stages["prepare"]["data"]["max_sampled_worker_rss_bytes"] is None
    metrics.end = Mock(side_effect=OSError("monitor failure"))
    measured.completed(context, StageName.PREPARE, None)
    assert store.is_complete(context, StageName.PREPARE)


def test_real_checkpoint_baseline_is_loaded_and_replays_do_not_inflate(database):
    queue = Queue()
    claim = make_claim(database, queue)
    durable = DurableCheckpoints(database, claim, None)
    batch = durable.started(claim.context, StageName.PREPARE)
    save(batch, index=0, total=2)
    assert batch.processed_units == 1
    expire(database)
    assert claim_next(database, queue, "resume", enabled=True) == "recovering"
    reconcile_indexing(database, queue)
    resumed = claim_next(database, queue, "resume", enabled=True)
    assert resumed.attempt == 2
    metrics, now = recorder(resumed.context)
    measured = MeasuredCheckpoints(DurableCheckpoints(database, resumed, None), metrics)
    batch = measured.started(resumed.context, StageName.PREPARE)
    assert batch.processed_units == 1
    save(batch, index=0, total=2)
    save(batch, index=1, total=2)
    now[0] = 2
    metrics.end(StageName.PREPARE, "succeeded")
    assert metrics.finish("succeeded")["stages"]["prepare"]["new_committed_units"] == 1


def test_waiting_jobs_emit_no_fake_processing_metrics(monkeypatch):
    monkeypatch.setattr(
        "recallcam_worker.indexing_service.claim_next", lambda *a, **kw: "waiting_for_stages"
    )
    metrics = Mock()
    monkeypatch.setattr("recallcam_worker.indexing_service.ProcessingMetrics", metrics)
    assert consume_once(None, Mock(), "fixture") == "waiting_for_stages"
    metrics.assert_not_called()


def test_report_is_json_with_settings_but_no_source_or_error_payload(context, caplog):
    metrics, _ = recorder(context)
    with caplog.at_level("INFO"):
        metrics.emit("succeeded")
    message = next(r.message for r in caplog.records if r.message.startswith("Processing metrics "))
    report = json.loads(message.removeprefix("Processing metrics "))
    assert report["metrics_version"] == 1 and report["status"] == "succeeded"
    assert "source_key" not in message and "claim_token" not in message
