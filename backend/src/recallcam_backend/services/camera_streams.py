"""One-time RTSP publish grants shared between FastAPI and the private recorder."""

import hashlib
import secrets
from contextlib import contextmanager
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from recallcam_shared.contracts.access import Role
from recallcam_shared.database.models import Camera, User
from recallcam_shared.settings import Settings


class StreamOwner(BaseModel):
    user_id: UUID
    auth_version: int
    camera_id: UUID
    timezone: str


@contextmanager
def stream_keys(settings: Settings):
    try:
        with Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
        ) as client:
            yield client
    except RedisError as exc:
        raise HTTPException(503, "Stream authorization is unavailable.") from exc


def grant_key(path: str, password: str) -> str:
    digest = hashlib.sha256(password.encode()).hexdigest()
    return f"recallcam:rtsp:{path}:{digest}"


def issue_grant(session: Session, settings: Settings, user_id: UUID, camera_id: UUID):
    camera = session.get(Camera, camera_id)
    if not camera or not camera.is_active:
        raise HTTPException(409, "Choose an active camera.")
    user = session.get(User, user_id)
    if not user or not user.is_active or user.role != Role.ADMINISTRATOR:
        raise HTTPException(403, "Only active administrators can publish footage.")
    owner = StreamOwner(
        user_id=user_id,
        auth_version=user.auth_version,
        camera_id=camera_id,
        timezone=camera.timezone,
    )
    path = f"sim/{uuid4().hex}"
    password = secrets.token_hex(24)
    with stream_keys(settings) as client:
        client.set(grant_key(path, password), owner.model_dump_json(), ex=60)
    return {"path": path, "password": password}
