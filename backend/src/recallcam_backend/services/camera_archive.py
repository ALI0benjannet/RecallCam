"""Camera-local archive views over stored simulator recordings."""

from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Date, DateTime, cast, func, select
from sqlalchemy.orm import Session

from recallcam_shared.contracts.jobs import JobStatus
from recallcam_shared.database.models import Camera, IndexingJob, Video

# P16 reserves the simulator's original filename namespace. Titles and descriptions
# can be edited. This is a display convention, never an authorization decision.
SIMULATOR_CLIP = Video.original_filename.regexp_match(r"^sim-[0-9a-f]{32}-[0-9]{5,}[.]mp4$")


class ArchiveClip(BaseModel):
    video_id: UUID
    start: datetime
    end: datetime
    indexing_status: JobStatus | Literal["not_indexed"]


class CameraDay(BaseModel):
    camera_id: UUID
    camera_name: str
    day: date
    timezone: str
    start: datetime
    end: datetime
    clips: list[ArchiveClip]


class ArchivePage(BaseModel):
    items: list[CameraDay]
    total: int
    page: int
    page_size: int


def camera_days(
    session: Session, search: str, day: date | None, page: int, page_size: int
) -> ArchivePage:
    # Split half-open intervals at local midnight, including a clip that straddles
    # midnight in both days. Converting both midnights independently preserves DST.
    local_start = func.timezone(Video.recording_timezone, Video.recording_start)
    local_last = func.timezone(
        Video.recording_timezone, Video.recording_end - timedelta(microseconds=1)
    )
    dates = func.generate_series(
        func.date_trunc("day", local_start),
        func.date_trunc("day", local_last),
        timedelta(days=1),
    ).column_valued("archive_date", joins_implicitly=True)
    footage = (
        select(
            Video.camera_id,
            Camera.name.label("camera_name"),
            Video.recording_timezone.label("zone"),
            cast(dates, Date).label("day"),
            Video.video_id,
            Video.recording_start,
            Video.recording_end,
        )
        .select_from(Video)
        .join(Camera, Camera.camera_id == Video.camera_id)
        .where(Video.upload_state == "ready", SIMULATOR_CLIP)
    )
    if search.strip():
        footage = footage.where(Camera.name.icontains(search.strip(), autoescape=True))
    clips = footage.cte("archive_clips")
    days = select(clips.c.camera_id, clips.c.zone, clips.c.day).distinct()
    if day is not None:
        days = days.where(clips.c.day == day)
    total = session.scalar(select(func.count()).select_from(days.subquery())) or 0
    selected = (
        days.order_by(clips.c.day.desc(), clips.c.camera_id, clips.c.zone)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .subquery()
    )
    latest = (
        select(IndexingJob.status)
        .where(IndexingJob.video_id == clips.c.video_id)
        .order_by(IndexingJob.enqueue_order.desc())
        .limit(1)
        .scalar_subquery()
    )
    rows = session.execute(
        select(
            clips,
            func.timezone(clips.c.zone, cast(clips.c.day, DateTime)).label("day_start"),
            func.timezone(clips.c.zone, cast(clips.c.day + 1, DateTime)).label("day_end"),
            latest.label("status"),
        )
        .join(
            selected,
            (clips.c.camera_id == selected.c.camera_id)
            & (clips.c.zone == selected.c.zone)
            & (clips.c.day == selected.c.day),
        )
        .order_by(
            clips.c.day.desc(),
            clips.c.camera_id,
            clips.c.zone,
            clips.c.recording_start,
            clips.c.video_id,
        )
    )
    result = {}
    for row in rows:
        key = row.camera_id, row.zone, row.day
        if key not in result:
            result[key] = CameraDay(
                camera_id=row.camera_id,
                camera_name=row.camera_name,
                timezone=row.zone,
                day=row.day,
                start=row.day_start,
                end=row.day_end,
                clips=[],
            )
        result[key].clips.append(
            ArchiveClip(
                video_id=row.video_id,
                start=row.recording_start,
                end=row.recording_end,
                indexing_status=row.status or "not_indexed",
            )
        )
    return ArchivePage(items=list(result.values()), total=total, page=page, page_size=page_size)
