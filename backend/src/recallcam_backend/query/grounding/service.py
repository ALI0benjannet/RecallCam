"""Internal R06 inference service over caller-authorized PNG samples, never storage URLs."""

import base64
import json
import logging
import math
import secrets
import struct
import tempfile
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from recallcam_backend.query.grounding.baseline import BaselineGrounder, BaselineParams, FrameSample
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.preparation import FrameReference
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.contracts.query import RankedCandidate
from recallcam_shared.embeddings.vectors import check_encoder, normalize
from recallcam_shared.settings import Settings

MAX_IMAGE_BYTES = 262144
MAX_REQUEST_BYTES = 64 * 1024**2


class FramePacket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: FrameReference
    png: str = Field(min_length=32, max_length=349528)


class GroundingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=300)
    candidate: RankedCandidate
    window: TimeRange
    frames: list[FramePacket] = Field(min_length=1, max_length=150)

    @model_validator(mode="after")
    def same_timeline(self):
        if not self.query.strip():
            raise ValueError("Grounding query must not be blank.")
        c, w = self.candidate, self.window
        if not w.t_start <= c.t_start < c.t_end <= w.t_end:
            raise ValueError("The window must contain the candidate.")
        origin = c.t_start_abs.timestamp() - c.t_start
        if any(
            abs(absolute.timestamp() - relative - origin) > 0.002
            for absolute, relative in [(w.t_start_abs, w.t_start), (w.t_end_abs, w.t_end)]
        ):
            raise ValueError("The grounding window has a different timeline.")
        previous = -1.0
        for frame in self.frames:
            r = frame.reference
            if (r.video_id, r.camera_id, r.index_revision_id) != (
                c.video_id,
                c.clip.camera_id,
                c.index_revision_id,
            ):
                raise ValueError("Frame identity differs from its candidate.")
            if not w.t_start <= r.t < w.t_end or r.t <= previous:
                raise ValueError("Frame timestamps must be ordered inside the window.")
            if abs(r.t_abs.timestamp() - r.t - origin) > 0.002:
                raise ValueError("Frame timestamp differs from the original timeline.")
            previous = r.t
        return self


def load_encoder(model, settings):
    import torch

    from recallcam_shared.embeddings.siglip import SigLIPEncoder

    torch.set_num_threads(settings.query_grounding_threads)
    return SigLIPEncoder(
        model,
        device=settings.query_grounding_device,
        local_files_only=settings.query_grounding_offline,
    )


class Samples:
    def __init__(self, space, frames):
        self.embedding_space, self.frames = space, frames

    def samples(self, request, fps):
        return self.frames


class GroundingService:
    def __init__(self, settings, loader):
        self.settings, self.loader = settings, loader
        self.model = ProcessingConfig.model_validate_json(
            settings.query_grounding_profile_path.read_text()
        ).visual_embedding_model
        self.encoder = None
        self.ready = False
        self.lock = threading.Lock()
        self.params = BaselineParams(
            fps=settings.query_grounding_fps,
            max_window_seconds=settings.query_grounding_max_window_seconds,
        )

    def ground(self, request):
        s, w = self.settings, request.window
        duration = w.t_end - w.t_start
        if (
            duration > s.query_grounding_max_window_seconds
            or len(request.frames) > s.query_grounding_max_frames
        ):
            raise HTTPException(
                422, "Grounding window or sample count exceeds the configured limit."
            )
        times = [f.reference.t for f in request.frames]
        tolerance = 1 / self.params.fps + 0.1
        gaps = [
            times[0] - w.t_start,
            w.t_end - times[-1],
            *[b - a for a, b in zip(times, times[1:], strict=False)],
        ]
        if len(times) > math.ceil(duration * self.params.fps) or max(gaps) > tolerance:
            raise HTTPException(422, "Frames do not cover the requested sampling grid.")
        if not self.lock.acquire(blocking=False):
            raise HTTPException(429, "Grounder is busy. Retry later.", headers={"Retry-After": "1"})
        try:
            with tempfile.TemporaryDirectory(prefix="grounding-") as folder:
                paths = []
                for i, frame in enumerate(request.frames):
                    try:
                        data = base64.b64decode(frame.png, validate=True)
                        if (
                            len(data) > MAX_IMAGE_BYTES
                            or data[:8] != b"\x89PNG\r\n\x1a\n"
                            or len(data) < 24
                        ):
                            raise ValueError
                        width, height = struct.unpack(">II", data[16:24])
                        if (width, height) != (
                            frame.reference.width,
                            frame.reference.height,
                        ) or not (
                            0 < width <= s.query_grounding_max_edge
                            and 0 < height <= s.query_grounding_max_edge
                        ):
                            raise ValueError
                        path = Path(folder) / f"{i:04d}.png"
                        path.write_bytes(data)
                        paths.append(path)
                    except (ValueError, TypeError):
                        raise HTTPException(422, "Invalid or oversized grounding image.") from None
                if self.encoder is None:
                    self.encoder = self.loader(self.model, s)
                    check_encoder(self.model, self.encoder)
                rows = []
                for start in range(0, len(paths), 8):
                    images = paths[start : start + 8]
                    vectors = self.encoder.encode_images(images)
                    if len(vectors) != len(images):
                        raise ValueError("Wrong frame embedding count.")
                    rows.extend(normalize(v, self.model.dimensions) for v in vectors)
                frames = [FrameSample(t, row) for t, row in zip(times, rows, strict=True)]
                moments = BaselineGrounder(
                    self.encoder, Samples(self.model.embedding_space, frames), self.params
                ).ground(request.query, request.candidate, request.window)
                self.ready = True
                return {"moments": [m.model_dump(mode="json") for m in moments]}
        except HTTPException:
            raise
        except Exception as error:
            self.encoder = None
            self.ready = False
            logging.warning("Temporal grounding failed (%s).", type(error).__name__)
            raise HTTPException(
                503, "Temporal grounding is unavailable. Check the service cache/configuration."
            ) from None
        finally:
            self.lock.release()


def create_app(settings: Settings | None = None, *, loader=load_encoder):
    settings = settings or Settings(_env_file=None)
    service = GroundingService(settings, loader)
    key = settings.query_grounding_api_key.get_secret_value()
    app = FastAPI(title="RecallCam temporal grounding", docs_url=None, redoc_url=None)
    app.state.grounding_service = service

    def authorize(authorization: str | None = Header(default=None)):
        if key and not secrets.compare_digest(
            (authorization or "").encode(), f"Bearer {key}".encode()
        ):
            raise HTTPException(401, "Invalid service credential.")

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", dependencies=[Depends(authorize)])
    def ready():
        if not service.ready:
            raise HTTPException(503, "Grounding encoder has not completed a request yet.")
        return {
            "status": "ok",
            "model": service.model.model_id,
            "model_version": service.model.model_version,
        }

    @app.post("/ground", dependencies=[Depends(authorize)])
    async def ground(request: Request):
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > MAX_REQUEST_BYTES:
                raise HTTPException(413, "Grounding request is too large.")
        try:
            value = GroundingInput.model_validate(json.loads(body))
        except ValueError:
            raise HTTPException(422, "Invalid grounding request or frame timeline.") from None
        return await run_in_threadpool(service.ground, value)

    return app
