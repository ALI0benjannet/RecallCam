"""Versioned camera line/zone configurations (P07) and their P01 representation."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from recallcam_backend.security import Principal
from recallcam_backend.services.audit import record_audit
from recallcam_shared.contracts.camera_configuration import (
    PRODUCER_VERSION,
    CameraConfigurationCreate,
    CameraConfigurationRead,
    reference_frame_id,
)
from recallcam_shared.contracts.perception import CameraConfiguration as CameraConfigurationRecord
from recallcam_shared.database.models import Artifact, Camera, CameraConfiguration, User, Video
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage


def latest_configuration(session: Session, camera_id: UUID) -> CameraConfiguration | None:
    return session.scalar(
        select(CameraConfiguration)
        .where(CameraConfiguration.camera_id == camera_id)
        .order_by(CameraConfiguration.version.desc())
        .limit(1)
    )


def to_record(row: CameraConfiguration) -> CameraConfigurationRecord:
    """The exact P01 record that processing jobs snapshot and perception consumes."""
    return CameraConfigurationRecord(
        schema_version=row.schema_version,
        producer_version=row.producer_version,
        camera_id=row.camera_id,
        configuration_id=row.configuration_id,
        version=row.version,
        reference_frame_id=row.reference_frame_id,
        lines=row.geometry.get("lines", []),
        zones=row.geometry.get("zones", []),
    )


def read_configuration(
    session: Session, row: CameraConfiguration, settings: Settings | None = None
) -> CameraConfigurationRead:
    creator = session.get(User, row.created_by) if row.created_by else None
    thumbnail_url = None
    if settings is not None and row.reference_video_id:
        thumbnail = session.scalar(
            select(Artifact)
            .join(Video)
            .where(
                Artifact.video_id == row.reference_video_id,
                Artifact.kind == "thumbnail",
                Video.upload_state == "ready",
            )
        )
        if thumbnail:
            thumbnail_url = S3Storage(settings).signed_read(
                thumbnail.bucket, thumbnail.object_key, thumbnail.content_type
            )
    return CameraConfigurationRead(
        configuration=to_record(row),
        reference_video_id=row.reference_video_id,
        reference_width=row.reference_width,
        reference_height=row.reference_height,
        note=row.note,
        created_by=row.created_by,
        created_by_name=creator.display_name if creator else "Deleted user",
        created_at=row.created_at,
        reference_thumbnail_url=thumbnail_url,
    )


def create_configuration(
    session: Session, camera_id: UUID, body: CameraConfigurationCreate, current: Principal
) -> CameraConfiguration:
    """Append an immutable version. Jobs keep the version captured in their snapshot."""
    camera = session.get(Camera, camera_id, with_for_update=True)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found.")
    if not camera.is_active:
        raise HTTPException(
            status_code=409, detail="Restore this camera before changing its lines and zones."
        )
    latest = (
        session.scalar(
            select(func.max(CameraConfiguration.version)).where(
                CameraConfiguration.camera_id == camera_id
            )
        )
        or 0
    )
    if body.base_version != latest:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Lines and zones were changed by someone else (now version {latest}). "
                "Reload to see the latest version before saving."
            ),
        )
    video = session.get(Video, body.reference_video_id)
    if video is None or video.camera_id != camera_id:
        raise HTTPException(
            status_code=422, detail="Choose a reference recording from this camera."
        )
    if video.upload_state != "ready" or not video.width or not video.height:
        raise HTTPException(
            status_code=422,
            detail="The reference recording must be fully uploaded with known dimensions.",
        )
    row = CameraConfiguration(
        camera_id=camera_id,
        version=latest + 1,
        geometry={
            "lines": [line.model_dump(mode="json") for line in body.lines],
            "zones": [zone.model_dump(mode="json") for zone in body.zones],
        },
        reference_frame_id=reference_frame_id(video.video_id),
        reference_video_id=video.video_id,
        reference_width=video.width,
        reference_height=video.height,
        note=body.note,
        created_by=current.user_id,
        producer_version=PRODUCER_VERSION,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="Another version was saved at the same time. Reload and retry."
        ) from error
    # Fails loudly if stored data could not be read back as the P01 record.
    to_record(row)
    record_audit(
        session,
        actor_id=current.user_id,
        action="camera.configuration_created",
        resource_type="camera",
        resource_id=camera_id,
        details={"version": row.version, "lines": len(body.lines), "zones": len(body.zones)},
    )
    session.commit()
    session.refresh(row)
    return row
