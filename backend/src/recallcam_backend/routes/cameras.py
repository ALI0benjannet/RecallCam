from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select

from recallcam_backend.dependencies import CurrentUser, DatabaseSession
from recallcam_backend.security import require_permission
from recallcam_backend.services import scene_references as scenes
from recallcam_backend.services.audit import record_audit
from recallcam_backend.services.camera_configurations import (
    create_configuration,
    latest_configuration,
    read_configuration,
)
from recallcam_backend.services.camera_streams import issue_grant
from recallcam_shared.contracts.access import Permission
from recallcam_shared.contracts.accounts import CameraCreate, CameraPage, CameraRead, CameraUpdate
from recallcam_shared.contracts.camera_configuration import (
    CameraConfigurationCreate,
    CameraConfigurationCurrent,
    CameraConfigurationPage,
    CameraConfigurationRead,
)
from recallcam_shared.database.models import Camera, CameraConfiguration, CameraSceneReference

router = APIRouter(prefix="/cameras", tags=["cameras"])


@router.post("/{camera_id}/publish", status_code=201)
@require_permission(Permission.VIDEOS_MANAGE)
def publish_camera(
    camera_id: UUID,
    request: Request,
    response: Response,
    current: CurrentUser,
    session: DatabaseSession,
) -> dict[str, str]:
    """Authorize one RTSP publisher. No media crosses this endpoint."""
    response.headers["Cache-Control"] = "no-store"
    return issue_grant(session, request.app.state.settings, current.user_id, camera_id)


@router.get("", response_model=CameraPage)
@require_permission(Permission.FOOTAGE_READ)
def list_cameras(
    session: DatabaseSession,
    search: str = Query(default="", max_length=200),
    include_archived: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> CameraPage:
    filters = []
    if not include_archived:
        filters.append(Camera.is_active.is_(True))
    if search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(or_(Camera.name.ilike(pattern), Camera.location.ilike(pattern)))
    total = session.scalar(select(func.count()).select_from(Camera).where(*filters)) or 0
    cameras = session.scalars(
        select(Camera)
        .where(*filters)
        .order_by(Camera.created_at.desc(), Camera.camera_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return CameraPage(
        items=[CameraRead.model_validate(camera) for camera in cameras],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=CameraRead, status_code=201)
@require_permission(Permission.CAMERAS_MANAGE)
def create_camera(body: CameraCreate, current: CurrentUser, session: DatabaseSession) -> CameraRead:
    camera = Camera(**body.model_dump(), created_by=current.user_id)
    session.add(camera)
    session.flush()
    record_audit(
        session,
        actor_id=current.user_id,
        action="camera.created",
        resource_type="camera",
        resource_id=camera.camera_id,
        details={"timezone": camera.timezone},
    )
    session.commit()
    return CameraRead.model_validate(camera)


@router.get("/{camera_id}", response_model=CameraRead)
@require_permission(Permission.FOOTAGE_READ)
def get_camera(camera_id: UUID, session: DatabaseSession) -> CameraRead:
    camera = session.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found.")
    return CameraRead.model_validate(camera)


@router.patch("/{camera_id}", response_model=CameraRead)
@require_permission(Permission.CAMERAS_MANAGE)
def update_camera(
    camera_id: UUID, body: CameraUpdate, current: CurrentUser, session: DatabaseSession
) -> CameraRead:
    camera = session.get(Camera, camera_id, with_for_update=True)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found.")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="Provide at least one camera change.")
    if any(changes.get(field, "present") is None for field in ("name", "timezone", "is_active")):
        raise HTTPException(
            status_code=400, detail="Name, timezone and active status cannot be null."
        )
    for field, value in changes.items():
        setattr(camera, field, value)
    record_audit(
        session,
        actor_id=current.user_id,
        action="camera.updated",
        resource_type="camera",
        resource_id=camera_id,
        details={"changed_fields": sorted(changes), "is_active": camera.is_active},
    )
    session.commit()
    return CameraRead.model_validate(camera)


def _require_camera(session, camera_id: UUID) -> Camera:
    camera = session.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found.")
    return camera


@router.get("/{camera_id}/configuration", response_model=CameraConfigurationCurrent)
@require_permission(Permission.FOOTAGE_READ)
def current_configuration(
    camera_id: UUID, request: Request, response: Response, session: DatabaseSession
) -> CameraConfigurationCurrent:
    """Latest line/zone version, or null when the camera has none yet."""
    _require_camera(session, camera_id)
    row = latest_configuration(session, camera_id)
    response.headers["Cache-Control"] = "no-store"
    return CameraConfigurationCurrent(
        current=read_configuration(session, row, request.app.state.settings) if row else None
    )


@router.get("/{camera_id}/configurations", response_model=CameraConfigurationPage)
@require_permission(Permission.FOOTAGE_READ)
def configuration_history(
    camera_id: UUID,
    session: DatabaseSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> CameraConfigurationPage:
    _require_camera(session, camera_id)
    filters = [CameraConfiguration.camera_id == camera_id]
    total = (
        session.scalar(select(func.count()).select_from(CameraConfiguration).where(*filters)) or 0
    )
    rows = session.scalars(
        select(CameraConfiguration)
        .where(*filters)
        .order_by(CameraConfiguration.version.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return CameraConfigurationPage(
        items=[read_configuration(session, row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/{camera_id}/configurations", response_model=CameraConfigurationRead, status_code=201)
@require_permission(Permission.CAMERAS_MANAGE)
def save_configuration(
    camera_id: UUID,
    body: CameraConfigurationCreate,
    request: Request,
    current: CurrentUser,
    session: DatabaseSession,
) -> CameraConfigurationRead:
    row = create_configuration(session, camera_id, body, current)
    return read_configuration(session, row, request.app.state.settings)


@router.get("/{camera_id}/scene-reference")
@require_permission(Permission.FOOTAGE_READ)
def current_scene(
    camera_id: UUID, response: Response, session: DatabaseSession
) -> scenes.SceneRead:
    _require_camera(session, camera_id)
    response.headers["Cache-Control"] = "no-store"
    row = session.get(CameraSceneReference, camera_id)
    return scenes.SceneRead.model_validate(row) if row else scenes.SceneRead(camera_id=camera_id)


@router.post("/{camera_id}/scene-reference/generate")
@require_permission(Permission.CAMERAS_MANAGE)
def generate_scene(
    camera_id: UUID,
    body: scenes.SceneSource,
    request: Request,
    response: Response,
    session: DatabaseSession,
) -> scenes.SceneDraft:
    response.headers["Cache-Control"] = "no-store"
    return scenes.generate(session, camera_id, body, request.app.state.settings)


@router.put("/{camera_id}/scene-reference")
@require_permission(Permission.CAMERAS_MANAGE)
def save_scene(
    camera_id: UUID,
    body: scenes.SceneSave,
    request: Request,
    current: CurrentUser,
    session: DatabaseSession,
) -> scenes.SceneRead:
    return scenes.change_scene(
        session, camera_id, current, request.app.state.settings, body.base_version, body
    )


@router.delete("/{camera_id}/scene-reference")
@require_permission(Permission.CAMERAS_MANAGE)
def clear_scene(
    camera_id: UUID,
    request: Request,
    current: CurrentUser,
    session: DatabaseSession,
    base_version: int = Query(ge=0),
) -> scenes.SceneRead:
    return scenes.change_scene(
        session, camera_id, current, request.app.state.settings, base_version, None
    )
