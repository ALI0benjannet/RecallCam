"""Camera-local settings and explicit, non-persisting VLM drafts."""

import hashlib
import hmac
import json
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from recallcam_backend.query.grounding.client import private_endpoint
from recallcam_backend.security import Principal
from recallcam_backend.services.audit import record_audit
from recallcam_shared.database.models import Artifact, Camera, CameraSceneReference, Video
from recallcam_shared.inference.vlm import HttpVLMClient, VLMError, VLMErrorCode, VLMImage
from recallcam_shared.media import create_thumbnail
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable

PROMPT_VERSION = "scene_reference.v2"
PROMPT = Path(__file__).resolve().parents[4] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]


class SceneSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference_video_id: UUID


class SceneText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: Description


class SceneDraft(SceneText):
    proof: str = Field(pattern=r"^[a-f0-9]{64}$")
    model_id: str
    model_version: str


class SceneSave(SceneSource, SceneText):
    base_version: int = Field(ge=0)
    draft: SceneDraft | None = None


class SceneRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    camera_id: UUID
    version: int = 0
    description: str | None = None
    method: str | None = None
    prompt_version: str | None = None
    model_id: str | None = None
    model_version: str | None = None
    updated_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


def eligible_video(session: Session, camera_id: UUID, video_id: UUID) -> Video:
    video = session.scalar(
        select(Video).where(
            Video.video_id == video_id,
            Video.camera_id == camera_id,
            Video.upload_state == "ready",
            Video.width > 0,
            Video.height > 0,
            select(Artifact.artifact_id)
            .where(Artifact.video_id == Video.video_id, Artifact.kind == "thumbnail")
            .exists(),
        )
    )
    if video is None:
        raise HTTPException(
            422, "Choose a fully uploaded recording with a preview from this camera."
        )
    return video


def active_camera(session: Session, camera_id: UUID, *, lock: bool = False) -> None:
    camera = session.get(Camera, camera_id, with_for_update=lock)
    if camera is None:
        raise HTTPException(404, "Camera not found.")
    if not camera.is_active:
        raise HTTPException(409, "Restore the camera before changing its scene reference.")


def sample_images(video: Video, settings: Settings) -> list[VLMImage]:
    count = min(3, settings.vlm_max_frames) if video.duration_seconds else 1
    images = []
    with TemporaryDirectory() as directory:
        source = Path(directory) / "original"
        S3Storage(settings).download(video.source_bucket, video.object_key, source, video.byte_size)
        for index in range(count):
            offset = (video.duration_seconds or 0) * (index + 0.5) / count
            target = Path(directory) / f"{index}.jpg"
            if create_thumbnail(source, target, settings, offset_seconds=offset):
                images.append(VLMImage(target.read_bytes()))
        if not images and create_thumbnail(source, Path(directory) / "first.jpg", settings):
            images.append(VLMImage((Path(directory) / "first.jpg").read_bytes()))
    if not images:
        raise HTTPException(422, "Could not read frames. Choose another recording.")
    return images


def draft_proof(settings: Settings, camera_id: UUID, video_id: UUID, draft: SceneDraft) -> str:
    """Authenticate generation metadata even when an admin edits the draft before saving."""
    data = json.dumps(
        [
            PROMPT_VERSION,
            str(camera_id),
            str(video_id),
            draft.description,
            draft.model_id,
            draft.model_version,
        ]
    ).encode()
    key = settings.jwt_signing_key.get_secret_value().encode()
    if len(key) < 32:
        raise HTTPException(503, "Scene draft signing is unavailable.")
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def generate(
    session: Session, camera_id: UUID, body: SceneSource, settings: Settings
) -> SceneDraft:
    active_camera(session, camera_id)
    video = eligible_video(session, camera_id, body.reference_video_id)
    if (
        not private_endpoint(str(settings.vlm_base_url))
        and not settings.scene_reference_external_provider_approved
    ):
        raise HTTPException(403, "External scene generation requires approval for footage frames.")
    try:
        with HttpVLMClient(settings) as client:
            images = sample_images(video, settings)
            # Release the read transaction before waiting for the provider.
            session.rollback()
            # A recording may have been removed while its samples were being decoded.
            active_camera(session, camera_id)
            eligible_video(session, camera_id, body.reference_video_id)
            session.rollback()
            reply = client.describe(
                system=PROMPT.read_text(encoding="utf-8"),
                prompt=f"Describe the stable layout in these {len(images)} camera samples.",
                images=images,
            )
        if reply.model != settings.vlm_model_id.strip():
            raise HTTPException(502, "The provider returned a different model. Check VLM settings.")
        text = reply.text.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
        if fenced:
            text = fenced.group(1).strip()
        result = SceneText.model_validate_json(text)
    except (StorageUnavailable, OSError) as error:
        raise HTTPException(503, "Could not prepare the scene samples. Try again.") from error
    except VLMError as error:
        if error.code == VLMErrorCode.TIMEOUT:
            raise HTTPException(504, "Scene generation timed out. Try again.") from error
        raise HTTPException(
            502, "Scene generation failed. Try again or enter text manually."
        ) from error
    except ValidationError as error:
        raise HTTPException(
            502, "The model returned an invalid scene description. Try again."
        ) from error
    draft = SceneDraft(
        description=result.description,
        model_id=settings.vlm_model_id.strip(),
        model_version=settings.vlm_model_version.strip(),
        proof="0" * 64,
    )
    draft.proof = draft_proof(settings, camera_id, body.reference_video_id, draft)
    return draft


def change_scene(
    session: Session,
    camera_id: UUID,
    current: Principal,
    settings: Settings,
    base_version: int,
    body: SceneSave | None,
) -> SceneRead:
    active_camera(session, camera_id, lock=True)
    row = session.get(CameraSceneReference, camera_id)
    if base_version != (row.version if row else 0):
        raise HTTPException(409, "The scene reference changed. Reload before saving.")
    draft = body.draft if body else None
    if body:
        eligible_video(session, camera_id, body.reference_video_id)
        if draft:
            expected = draft_proof(settings, camera_id, body.reference_video_id, draft)
            if not hmac.compare_digest(expected, draft.proof):
                raise HTTPException(422, "Generate a draft from the selected recording again.")
    elif not row or not row.description:
        return SceneRead.model_validate(row) if row else SceneRead(camera_id=camera_id)
    if row is None:
        row = CameraSceneReference(camera_id=camera_id)
        session.add(row)
    row.version = base_version + 1
    row.description = body.description if body else None
    row.method = "ai_assisted" if draft else "manual" if body else "cleared"
    row.prompt_version = PROMPT_VERSION if draft else None
    row.model_id = draft.model_id if draft else None
    row.model_version = draft.model_version if draft else None
    row.updated_by = current.user_id
    record_audit(
        session,
        actor_id=current.user_id,
        action="camera.scene_saved" if body else "camera.scene_cleared",
        resource_type="camera",
        resource_id=camera_id,
        details={"version": row.version, "method": row.method},
    )
    session.commit()
    return SceneRead.model_validate(row)
