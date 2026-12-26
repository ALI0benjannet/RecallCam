import json
from datetime import UTC, datetime

from fastapi import APIRouter, Query, Request, Response
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import func, select, text

from recallcam_backend.dependencies import DatabaseSession
from recallcam_backend.routes.jobs import read_consumer
from recallcam_backend.security import authenticated_endpoint, require_permission
from recallcam_backend.services.processing_metrics import read_processing_history
from recallcam_shared.contracts.access import Permission
from recallcam_shared.database.models import Artifact, IndexingJob, JobStage, MediaJob, Video
from recallcam_shared.model_observations import ModelName, read_observation
from recallcam_shared.model_probes import check_model
from recallcam_shared.monitoring import WORKER_HEARTBEAT_KEY
from recallcam_shared.processing_metrics import ProcessingHistory
from recallcam_shared.system_health import (
    HEALTH_KEY,
    RESOURCE_HISTORY_KEY,
    RESOURCE_HISTORY_LIMIT,
    RESOURCE_HISTORY_SECONDS,
    HealthSnapshot,
    ResourceSample,
)

router = APIRouter(prefix="/services", tags=["health"])


@router.post("/models/{name}/check")
@require_permission(Permission.QUERIES_CREATE)
def refresh_model(name: ModelName, request: Request, response: Response) -> dict:
    """Explicit request-owned inference. GET status/metrics never reach a model."""
    response.headers["Cache-Control"] = "no-store"
    return check_model(request.app.state.settings, name)


@router.get("/processing-metrics", response_model=ProcessingHistory)
@require_permission(Permission.MODELS_MANAGE)
def processing_metrics(
    response: Response,
    session: DatabaseSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
) -> ProcessingHistory:
    response.headers["Cache-Control"] = "no-store"
    return read_processing_history(session, page=page, page_size=page_size)


def read_snapshot(settings, now: datetime) -> dict:
    state = "unavailable"
    snapshot, age = None, None
    try:
        with Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            retry=Retry(NoBackoff(), 0),
        ) as client:
            payload = client.get(HEALTH_KEY)
        if payload is not None:
            if len(payload) > 65536:
                raise ValueError("Oversized snapshot")
            snapshot = HealthSnapshot.model_validate_json(payload)
            if snapshot.collected_at.tzinfo is None:
                raise ValueError("Missing timezone")
            age = (now - snapshot.collected_at).total_seconds()
            if age < -5:
                raise ValueError("Future snapshot")
            age = max(0, age)
            state = "fresh" if age <= settings.health_collection_interval_seconds * 3 else "stale"
    except (RedisError, ValueError, TypeError):
        snapshot, age = None, None
    return {"state": state, "age_seconds": age, "snapshot": snapshot}


def read_resource_history(settings, now: datetime) -> dict:
    samples = {}
    try:
        with Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            retry=Retry(NoBackoff(), 0),
        ) as client:
            values = client.lrange(RESOURCE_HISTORY_KEY, 0, RESOURCE_HISTORY_LIMIT - 1)
        for value in values:
            try:
                if len(value) > 2048:
                    continue
                sample = ResourceSample.model_validate_json(value)
                if sample.collected_at.tzinfo is None:
                    continue
                age = (now - sample.collected_at).total_seconds()
                if 0 <= age <= RESOURCE_HISTORY_SECONDS:
                    samples[sample.collected_at] = sample
            except (ValueError, TypeError):
                continue
    except (RedisError, ValueError, TypeError):
        return {"state": "unavailable", "samples": []}
    return {"state": "available", "samples": [samples[key] for key in sorted(samples)]}


@router.get("/metrics")
@require_permission(Permission.MODELS_MANAGE)
def system_metrics(request: Request, response: Response, session: DatabaseSession) -> dict:
    response.headers["Cache-Control"] = "no-store"
    session.execute(text("SET LOCAL statement_timeout = '2000ms'"))
    counts = {}
    for name, model in (("indexing", IndexingJob), ("playback", MediaJob)):
        counts[name] = dict(
            session.execute(select(model.status, func.count()).group_by(model.status)).all()
        )
    active = (
        session.execute(
            select(
                IndexingJob.job_id,
                Video.title,
                IndexingJob.current_stage,
                JobStage.processed_units,
                JobStage.total_units,
                JobStage.unit,
            )
            .join(Video, Video.video_id == IndexingJob.video_id)
            .outerjoin(
                JobStage,
                (JobStage.job_id == IndexingJob.job_id)
                & (JobStage.stage == IndexingJob.current_stage),
            )
            .where(IndexingJob.status == "running")
            .order_by(IndexingJob.enqueue_order)
            .limit(10)
        )
        .mappings()
        .all()
    )
    originals = session.scalar(
        select(func.coalesce(func.sum(Video.byte_size), 0)).where(Video.upload_state == "ready")
    )
    artifacts = session.scalar(select(func.coalesce(func.sum(Artifact.byte_size), 0)))
    now = datetime.now(UTC)
    settings = request.app.state.settings
    return {
        "served_at": now,
        "telemetry": read_snapshot(settings, now),
        "resource_history": read_resource_history(settings, now),
        "models": {name: read_observation(settings, name) for name in ("vlm", "llm")},
        "consumer": read_consumer(settings),
        "jobs": counts,
        "active_jobs": [dict(row) for row in active],
        "registered_storage": {"original_bytes": originals, "artifact_bytes": artifacts},
    }


@router.get("/status")
@authenticated_endpoint
def service_status(request: Request, response: Response) -> dict:
    worker = {"connected": False, "mode": "unknown", "message": "No recent worker heartbeat."}
    try:
        with Redis.from_url(
            request.app.state.settings.redis_url.get_secret_value(),
            socket_connect_timeout=1,
            socket_timeout=1,
            decode_responses=True,
        ) as client:
            payload = client.get(WORKER_HEARTBEAT_KEY)
        if payload:
            heartbeat = json.loads(payload)
            if heartbeat.get("mode") == "standby":
                worker = {
                    "connected": True,
                    "mode": "standby",
                    "message": "Worker connected in standby. No videos are processed.",
                }
            elif heartbeat.get("mode") == "media":
                worker = {
                    "connected": True,
                    "mode": "media",
                    "message": (
                        "Worker connected for playback preparation and recording "
                        "retention. AI indexing is unavailable."
                    ),
                }
    except (RedisError, ValueError, AttributeError):
        worker["message"] = "Worker presence cannot be checked: heartbeat storage is unavailable."
    models = {name: read_observation(request.app.state.settings, name) for name in ("vlm", "llm")}
    response.headers["Cache-Control"] = "no-store"
    return {
        "backend": {
            "connected": True,
            "message": "Backend API and authentication database reachable.",
        },
        "worker": worker,
        **models,
    }
