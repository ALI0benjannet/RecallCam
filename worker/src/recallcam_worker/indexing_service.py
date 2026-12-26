"""One sequential consumer per worker process. Admission is global across processes."""

import logging
from collections.abc import Callable
from threading import Event, Thread

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.inference.measurements import collect_model_calls
from recallcam_shared.media_queue import redis_connection
from recallcam_shared.monitoring import INDEXING_HEARTBEAT_KEY, WORKER_HEARTBEAT_TTL
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable
from recallcam_worker.checkpoints import DurableCheckpoints, Publisher
from recallcam_worker.claims import LEASE, Claim, LostClaim, claim_next, renew
from recallcam_worker.indexing_outbox import INDEXING_QUEUE
from recallcam_worker.metric_store import MetricStore
from recallcam_worker.metrics import MeasuredCheckpoints, ProcessingMetrics
from recallcam_worker.pipeline import STAGES, run_pipeline

# Safe default for the unconfigured/standalone runner. The production consumer
# assembles real stages and binds a fresh publisher to EACH admitted claim.
PUBLISH_REVISION: Publisher | None = None


def report(client, state: str) -> None:
    try:
        client.set(INDEXING_HEARTBEAT_KEY, state, ex=WORKER_HEARTBEAT_TTL)
    except RedisError:
        logging.warning("Cannot report indexing presence.")


def keep_lease(factory, claim: Claim, client, done: Event) -> None:
    while not done.wait(LEASE.total_seconds() / 4):
        try:
            renew(factory, claim)
        except LostClaim:
            return
        except SQLAlchemyError:
            logging.warning("Cannot renew indexing lease. Further commits require ownership.")
            continue
        report(client, "running")


def consume_once(
    factory,
    client,
    identity: str,
    *,
    stages=STAGES,
    publish: Publisher | None = None,
    publisher_factory: Callable[[Claim], Publisher] | None = None,
    metrics_interval_seconds: float = 5,
) -> str:
    enabled = (
        (publish is not None or publisher_factory is not None)
        and tuple(s.name for s in stages) == tuple(StageName)
        and all(s.run is not None for s in stages)
    )
    claim = claim_next(factory, client, identity, enabled=enabled)
    if isinstance(claim, str):
        if claim != "busy":
            report(client, claim)
        return claim
    # A crash before ZREM is safe. The outbox removes stale members.
    done = Event()
    heartbeat = Thread(
        target=keep_lease, args=(factory, claim, client, done), name="indexing-lease", daemon=True
    )
    heartbeat.start()
    metrics = ProcessingMetrics(
        claim.context,
        claim.attempt,
        claim.settings,
        sink=MetricStore(factory, claim),
        write_interval_seconds=metrics_interval_seconds,
        queue_wait_seconds=claim.queue_wait_seconds,
    )
    state = "interrupted"
    try:
        try:
            client.zrem(INDEXING_QUEUE, claim.member)
        except RedisError:
            logging.warning("Indexing queue cleanup deferred.")
        report(client, "running")
        with collect_model_calls(metrics.model_called):
            run_pipeline(
                claim.context,
                MeasuredCheckpoints(
                    DurableCheckpoints(
                        factory, claim, publisher_factory(claim) if publisher_factory else publish
                    ),
                    metrics,
                ),
                stages,
            )
        state = "idle"
    except LostClaim:
        state = "lost_claim"
        return "lost_claim"
    except Exception as error:
        logging.error(
            "Indexing job %s interrupted (%s).", claim.context.job_id, type(error).__name__
        )
        state = "interrupted"
    finally:
        metrics.emit("succeeded" if state == "idle" else state)
        done.set()
        heartbeat.join(timeout=2)
    report(client, state)
    return state


def run_indexing_consumer(factory, settings, stopped: Event, identity: str) -> None:
    from recallcam_worker.processing_runtime import configured_stages
    from recallcam_worker.publication import ValidatedRevisionPublisher

    with redis_connection(settings) as client:
        storage = None
        while not stopped.is_set():
            try:
                if storage is None:
                    candidate = S3Storage(settings)
                    stages = configured_stages(factory, candidate, settings)
                    storage = candidate
                consume_once(
                    factory,
                    client,
                    identity,
                    stages=stages,
                    publisher_factory=ValidatedRevisionPublisher,
                    metrics_interval_seconds=settings.processing_metrics_interval_seconds,
                )
            except StorageUnavailable:
                report(client, "waiting_for_configuration")
                logging.warning("Indexing requires configured private object storage.")
            except (RedisError, SQLAlchemyError, ValueError):
                logging.warning("Indexing admission unavailable. Will retry.")
            stopped.wait(3)
