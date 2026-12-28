"""P16 private MediaMTX authorization callback and closed-segment storage worker."""

import hashlib
import logging
import re
import subprocess
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, SecretStr
from sqlalchemy import select

from recallcam_backend.security import Principal
from recallcam_backend.services.camera_streams import StreamOwner, grant_key, stream_keys
from recallcam_backend.services.videos import (
    claim_upload,
    fail_upload,
    finish_upload,
    register_video,
)
from recallcam_shared.contracts.access import Role
from recallcam_shared.contracts.videos import VideoCreate
from recallcam_shared.database.connection import create_database_engine, create_session_factory
from recallcam_shared.database.models import Camera, User, Video
from recallcam_shared.settings import Settings

LOG = logging.getLogger("uvicorn.error")
SPOOL = Path("/app/streams/sim")


class MediaRequest(BaseModel):
    action: str
    protocol: str
    path: str
    user: str = ""
    password: SecretStr = SecretStr("")


def publisher(session, owner):
    user = session.get(User, owner.user_id)
    camera = session.get(Camera, owner.camera_id)
    if (
        not user
        or not user.is_active
        or user.role != Role.ADMINISTRATOR
        or user.auth_version != owner.auth_version
        or not camera
        or not camera.is_active
    ):
        raise HTTPException(403, "Publishing access revoked.")
    return Principal.from_user(user), camera


def authorize_publish(payload: MediaRequest, settings, factory, spool: Path):
    secret = payload.password.get_secret_value()
    if (
        payload.protocol != "rtsp"
        or payload.action != "publish"
        or payload.user != "sim"
        or not re.fullmatch("sim/[0-9a-f]{32}", payload.path)
        or not re.fullmatch("[0-9a-f]{48}", secret)
    ):
        raise HTTPException(401, "Publish grant required.")
    with stream_keys(settings) as client:
        value = client.getdel(grant_key(payload.path, secret))
    if not value:
        raise HTTPException(401, "Invalid or expired publish grant.")
    owner = StreamOwner.model_validate_json(value)
    with factory() as session:
        publisher(session, owner)
    folder = spool / payload.path.split("/")[1]
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "owner.json").write_text(owner.model_dump_json(), encoding="utf-8")


def segment_start(session, camera_id: UUID, stream_id: UUID, captured: datetime):
    """Remove subsecond RTSP reception jitter only within one continuous publication."""
    tolerance = timedelta(milliseconds=250)
    previous = session.scalar(
        select(Video.recording_end)
        .where(
            Video.camera_id == camera_id,
            Video.upload_state == "ready",
            Video.recording_start < captured,
            Video.recording_end.between(captured - tolerance, captured + tolerance),
            Video.original_filename.startswith(f"sim-{stream_id.hex}-"),
        )
        .order_by(Video.recording_start.desc())
        .limit(1)
    )
    return previous or captured


def ingest(segment: Path, factory, settings: Settings):
    """One closed segment -> one stable recording, including after a worker restart."""
    folder = segment.parent
    owner = StreamOwner.model_validate_json((folder / "owner.json").read_bytes())
    stream_id = UUID(hex=folder.name)
    # MediaMTX names files by the time of the first received sample (%s-%f, UTC).
    stamp = segment.name.removesuffix(".mp4.ready")
    if not re.fullmatch(r"[0-9]+-[0-9]{6}", stamp):
        raise ValueError("Invalid MediaMTX timestamp.")
    captured = datetime.fromtimestamp(int(stamp.split("-")[0]), UTC).replace(
        microsecond=int(stamp.split("-")[1])
    )
    video_id = uuid5(stream_id, stamp)
    with factory() as session:
        video = session.get(Video, video_id)
        if video and video.upload_state in {"ready", "deleting"}:
            return
        actor, camera = publisher(session, owner)
        name = camera.name
        if video is None:
            captured = segment_start(session, owner.camera_id, stream_id, captured)
    if not 0 < segment.stat().st_size <= settings.upload_max_bytes:
        raise ValueError("Segment exceeds the storage policy or is empty.")
    with TemporaryDirectory(dir=settings.data_dir) as scratch:
        path = Path(scratch) / "recording.mp4"
        # Remux just this closed fMP4 for browser seeks. Never concatenate the day.
        subprocess.run(
            [
                settings.ffmpeg_binary,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-i",
                str(segment),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(path),
            ],
            check=True,
            timeout=120,
            capture_output=True,
        )
        with path.open("rb") as source:
            checksum = hashlib.file_digest(source, "sha256").hexdigest()
        if video is None:
            start = captured.astimezone(ZoneInfo(owner.timezone))
            body = VideoCreate(
                camera_id=owner.camera_id,
                recording_start=start,
                original_filename=f"sim-{stream_id.hex}-{stamp.replace('-', '')}.mp4",
                expected_byte_size=path.stat().st_size,
                title=f"Simulated · {name} · {start:%Y-%m-%d %H:%M:%S}",
                description="MediaMTX RTSP replay. Times refer to the simulated camera.",
            )
            with factory() as session:
                register_video(session, body, actor, settings, video_id=video_id)
        ticket = claim_upload(factory, video_id, actor, settings)
        try:
            if path.stat().st_size != ticket.expected_bytes:
                raise ValueError("The segment size changed during recovery.")
            finish_upload(factory, ticket, path, checksum, actor, settings)
        except Exception:
            fail_upload(factory, ticket, "RTSP segment storage failed. Recorder will retry.")
            raise


def collect(spool: Path, factory, settings: Settings, stop: Event):
    """A single recorder owns the persistent spool. Never consume an open MP4."""
    retry_at = {}
    while not stop.is_set():
        try:
            for segment in sorted(spool.glob("*/*.mp4.ready")):
                if stop.is_set():
                    return
                if retry_at.get(segment, 0) > time.monotonic():
                    continue
                try:
                    ingest(segment, factory, settings)
                    retry_at.pop(segment, None)
                    segment.unlink()
                    (segment.parent / "owner.json").touch()
                except Exception as exc:
                    retry_at[segment] = time.monotonic() + 60
                    LOG.error("RTSP segment %s pending: %s", segment.name, type(exc).__name__)
            # Reap empty manifests from disconnected or abandoned sessions.
            for manifest in spool.glob("*/owner.json"):
                age = datetime.now(UTC).timestamp() - manifest.stat().st_mtime
                if age > timedelta(days=1).total_seconds() and not any(
                    manifest.parent.glob("*.mp4*")
                ):
                    manifest.unlink()
                    manifest.parent.rmdir()
        except OSError as exc:
            LOG.error("RTSP spool unavailable: %s", type(exc).__name__)
        stop.wait(3)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    engine = create_database_engine(settings)
    factory = create_session_factory(engine)
    app.state.factory = factory
    app.state.settings = settings
    SPOOL.mkdir(exist_ok=True, parents=True)
    stop = Event()
    thread = Thread(target=collect, args=(SPOOL, factory, settings, stop), daemon=True)
    thread.start()
    app.state.thread = thread
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=35)
        engine.dispose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/live")
def live(request: Request):
    if not request.app.state.thread.is_alive():
        raise HTTPException(503, "Recorder stopped.")
    return Response(status_code=204)


@app.post("/authorize")
def authorize(body: MediaRequest, request: Request):
    authorize_publish(body, request.app.state.settings, request.app.state.factory, SPOOL)
    return Response(status_code=204)
