"""Administrator processing queue and explicit request actions."""

from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import TypeAdapter
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import case, func, select

from recallcam_backend.dependencies import CurrentUser, DatabaseSession
from recallcam_backend.security import require_permission
from recallcam_backend.services.indexing_jobs import (
    read_job,
    read_jobs,
    request_processing,
    resolve_configuration,
    retry_processing,
)
from recallcam_shared.contracts.access import Permission
from recallcam_shared.contracts.indexing_jobs import ConsumerStatus, JobPage, JobRead
from recallcam_shared.contracts.jobs import JobStatus
from recallcam_shared.database.models import IndexingJob, Video
from recallcam_shared.monitoring import INDEXING_HEARTBEAT_KEY

consumer_status = TypeAdapter(ConsumerStatus)


def read_consumer(settings) -> ConsumerStatus:
    try:
        with Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            retry=Retry(NoBackoff(), 0),
            decode_responses=True,
        ) as client:
            state = client.get(INDEXING_HEARTBEAT_KEY)
        return consumer_status.validate_python(state) if state is not None else "offline"
    except (RedisError, ValueError):
        return "unknown"


router = APIRouter(tags=["processing"])


@router.post("/jobs/{job_id}/configuration", response_model=JobRead)
@require_permission(Permission.JOBS_MANAGE)
def resolve_job_configuration(
    job_id: UUID, request: Request, current: CurrentUser, session: DatabaseSession
) -> JobRead:
    job = resolve_configuration(session, job_id, current, request.app.state.settings)
    return read_job(session, job.job_id, request.app.state.settings)


@router.post("/videos/{video_id}/process", status_code=202, response_model=JobRead)
@require_permission(Permission.JOBS_MANAGE)
def process_video(
    video_id: UUID, request: Request, current: CurrentUser, session: DatabaseSession
) -> JobRead:
    job = request_processing(session, video_id, current, request.app.state.settings)
    return read_job(session, job.job_id, request.app.state.settings)


@router.get("/jobs", response_model=JobPage)
@require_permission(Permission.JOBS_MANAGE)
def list_jobs(
    request: Request,
    response: Response,
    session: DatabaseSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    status: JobStatus | None = None,
) -> JobPage:
    filters = [Video.upload_state != "deleting"]
    if status is not None:
        filters.append(IndexingJob.status == status.value)
    total = (
        session.scalar(select(func.count()).select_from(IndexingJob).join(Video).where(*filters))
        or 0
    )
    active = IndexingJob.status.in_(("pending_publication", "queued", "running"))
    jobs = session.scalars(
        select(IndexingJob.job_id)
        .join(Video)
        .where(*filters)
        .order_by(
            case((IndexingJob.status == "running", 0), (active, 1), else_=2),
            case((active, IndexingJob.enqueue_order)),
            IndexingJob.updated_at.desc(),
            IndexingJob.job_id,
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    response.headers["Cache-Control"] = "no-store"
    return JobPage(
        consumer=read_consumer(request.app.state.settings),
        items=read_jobs(session, list(jobs), request.app.state.settings),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/jobs/{job_id}", response_model=JobRead)
@require_permission(Permission.JOBS_MANAGE)
def get_job(
    job_id: UUID, request: Request, response: Response, session: DatabaseSession
) -> JobRead:
    response.headers["Cache-Control"] = "no-store"
    return read_job(session, job_id, request.app.state.settings)


@router.post("/jobs/{job_id}/retry", status_code=202, response_model=JobRead)
@require_permission(Permission.JOBS_MANAGE)
def retry_job(
    job_id: UUID, request: Request, current: CurrentUser, session: DatabaseSession
) -> JobRead:
    job = retry_processing(session, job_id, current, request.app.state.settings)
    return read_job(session, job.job_id, request.app.state.settings)
