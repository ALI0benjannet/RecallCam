"""P17 attempt measurements. Internal log format, not a publication or benchmark receipt."""

import json
import logging
import os
import platform
import time
from pathlib import Path
from uuid import uuid4

from recallcam_shared.processing_metrics import ModelCallTotals, merge_model_calls


def worker_rss_bytes():
    """Current Linux worker RSS only. Missing counters remain unknown, never zero."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None


def observe(action, *args):
    """Metrics never change checkpoint acceptance, failure or publication semantics."""
    try:
        action(*args)
    except Exception:
        logging.warning("A processing measurement is unavailable.")


class ProcessingMetrics:
    def __init__(
        self,
        context,
        attempt,
        settings,
        *,
        clock=time.monotonic,
        cpu=time.process_time,
        rss=worker_rss_bytes,
        sink=None,
        write_interval_seconds=5,
        queue_wait_seconds=None,
    ):
        self.clock, self.cpu, self.rss = clock, cpu, rss
        self.start, self.cpu_start = clock(), cpu()
        self.stages = {}
        self.active_stage = None
        self.sink, self.write_interval = sink, write_interval_seconds
        self.last_write = float("-inf")
        self.data = {
            "metrics_version": 1,
            "report_id": str(uuid4()),
            "job_id": str(context.job_id),
            "video_id": str(context.video_id),
            "index_revision_id": str(context.index_revision_id),
            "config_revision": context.config_revision,
            "attempt": attempt,
            "settings": settings.model_dump(mode="json"),
            "environment": {
                "system": platform.system(),
                "machine": platform.machine(),
                "python": platform.python_version(),
                "visible_cpu_count": os.cpu_count(),
            },
            "status": "running",
            "queue_wait_seconds": queue_wait_seconds,
            "model_calls": [],
        }
        observe(self.persist, True)

    def persist(self, force=False):
        if self.sink is None:
            return
        now = self.clock()
        if force or now - self.last_write >= self.write_interval:
            # Throttle failed writes as well as successful ones.
            self.last_write = now
            self.sink(self.finish(self.data["status"]))

    def sample(self, item):
        try:
            value = self.rss()
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                item["max_sampled_worker_rss_bytes"] = max(
                    item.get("max_sampled_worker_rss_bytes") or 0, value
                )
        except Exception:
            pass  # A monitoring failure must not turn successful processing into a retry.

    def begin(self, stage, writer=None):
        self.active_stage = stage.value
        resumed = writer is not None and getattr(writer, "checkpoint", None) is not None
        baseline = getattr(writer, "processed_units", None) if resumed else 0
        item = {
            "status": "running",
            "resumed": resumed,
            "committed_batches": 0,
            "new_committed_units": 0 if baseline is not None else None,
            "unit": None,
            "max_sampled_worker_rss_bytes": None,
            "model_calls": [],
        }
        self.stages[stage.value] = {
            "data": item,
            "start": self.clock(),
            "cpu": self.cpu(),
            "baseline": baseline,
            "last_batch": getattr(getattr(writer, "checkpoint", None), "batch_index", -1),
        }
        self.sample(item)
        observe(self.persist, True)

    def model_called(self, measurement: ModelCallTotals):
        if self.active_stage is None:
            return
        item = self.stages[self.active_stage]["data"]
        item["model_calls"] = [
            value.model_dump()
            for value in merge_model_calls(
                [[ModelCallTotals.model_validate(v) for v in item["model_calls"]], [measurement]]
            )
        ]
        # Report attempted work even if a later output/checkpoint fails.
        observe(self.persist)

    def saved(self, stage, batch_index, processed, unit):
        state = self.stages[stage.value]
        if batch_index > state["last_batch"]:
            state["last_batch"] = batch_index
            item = state["data"]
            item["committed_batches"] += 1
            item["unit"] = unit
            if state["baseline"] is not None:
                item["new_committed_units"] = processed - state["baseline"]
            self.sample(item)
            observe(self.persist)

    def end(self, stage, status):
        if stage.value not in self.stages:
            self.begin(stage)
        state = self.stages[stage.value]
        item = state["data"]
        item["status"] = status
        item["elapsed_seconds"] = max(0, self.clock() - state["start"])
        item["worker_cpu_seconds"] = max(0, self.cpu() - state["cpu"])
        units, elapsed = item["new_committed_units"], item["elapsed_seconds"]
        item["new_committed_units_per_second"] = (
            units / elapsed if units is not None and elapsed > 0 else None
        )
        self.sample(item)
        self.active_stage = None
        observe(self.persist, True)

    def skip(self, stage):
        self.stages[stage.value] = {"data": {"status": "skipped_completed"}}

    def finish(self, status):
        stages = {}
        for key, state in self.stages.items():
            item = state["data"].copy()
            if item["status"] == "running":
                elapsed = max(0, self.clock() - state["start"])
                units = item["new_committed_units"]
                item.update(
                    elapsed_seconds=elapsed,
                    worker_cpu_seconds=max(0, self.cpu() - state["cpu"]),
                    new_committed_units_per_second=(
                        units / elapsed if units is not None and elapsed > 0 else None
                    ),
                )
            stages[key] = item
        self.data.update(
            status=status,
            elapsed_seconds=max(0, self.clock() - self.start),
            worker_cpu_seconds=max(0, self.cpu() - self.cpu_start),
            stages=stages,
            model_calls=[
                value.model_dump()
                for value in merge_model_calls(
                    [
                        [ModelCallTotals.model_validate(v) for v in s.get("model_calls", [])]
                        for s in stages.values()
                    ]
                )
            ],
        )
        return self.data.copy()

    def emit(self, status):
        try:
            document = self.finish(status)
            if self.sink:
                observe(self.sink, document)
            logging.info("Processing metrics %s", json.dumps(document, allow_nan=False))
        except Exception:
            logging.warning("Processing metrics could not be reported.")


class MeasuredBatches:
    def __init__(self, writer, metrics, stage):
        self.writer, self.metrics, self.stage = writer, metrics, stage

    def __getattr__(self, name):
        return getattr(self.writer, name)

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        self.writer.save(
            batch_index, manifest, processed=processed, total=total, unit=unit, persist=persist
        )
        # Count only after the durable writer accepts the batch; replays do not add work.
        observe(self.metrics.saved, self.stage, batch_index, processed, unit)


class MeasuredCheckpoints:
    def __init__(self, checkpoints, metrics):
        self.checkpoints, self.metrics = checkpoints, metrics

    def is_complete(self, context, stage):
        complete = self.checkpoints.is_complete(context, stage)
        if complete:
            observe(self.metrics.skip, stage)
        return complete

    def started(self, context, stage):
        writer = self.checkpoints.started(context, stage)
        observe(self.metrics.begin, stage, writer)
        return MeasuredBatches(writer, self.metrics, stage)

    def completed(self, context, stage, result):
        self.checkpoints.completed(context, stage, result)
        observe(self.metrics.end, stage, "succeeded")

    def failed(self, context, stage, error):
        try:
            self.checkpoints.failed(context, stage, error)
        finally:
            observe(self.metrics.end, stage, "failed")
