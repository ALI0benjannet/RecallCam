"""Internal query-only encoding service. Run one process per encoder family.

Model identity comes from the tracked processing profile. Weights are loaded lazily
outside the application API, using the same encoders as indexing. No storage or DB access.
"""

import json
import logging
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.embeddings.vectors import EmbeddingError, check_encoder, normalize
from recallcam_shared.settings import Settings

Text = Annotated[str, Field(min_length=1, max_length=4096)]
MAX_BODY = 128 * 1024


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=300)
    input: Text | Annotated[list[Text], Field(min_length=1, max_length=16)]
    encoding_format: str = Field(default="float", pattern="^float$")
    dimensions: int | None = Field(default=None, ge=1)


def model_settings(settings: Settings) -> ModelSettings:
    profile = ProcessingConfig.model_validate_json(
        settings.query_embedding_profile_path.read_text()
    )
    role = settings.query_embedding_role
    model = getattr(profile, f"{role}_embedding_model")
    for suffix, value in (
        ("model_id", model.model_id),
        ("model_version", model.model_version),
        ("space", model.embedding_space),
        ("dimensions", model.dimensions),
    ):
        selected = getattr(settings, f"query_{role}_embedding_{suffix}")
        if selected and selected != value:
            raise ValueError(
                f"QUERY_{role.upper()}_EMBEDDING_{suffix.upper()} differs from profile."
            )
    if not model.embedding_space or not model.dimensions:
        raise ValueError("The query encoder requires a pinned embedding space and dimension.")
    return model


def load_encoder(settings: Settings, model: ModelSettings):
    # Optional ML dependencies are imported only in this inference service process.
    import torch

    from recallcam_shared.embeddings.e5 import E5Encoder
    from recallcam_shared.embeddings.siglip import SigLIPEncoder

    torch.set_num_threads(settings.query_embedding_threads)
    encoder = E5Encoder if settings.query_embedding_role == "text" else SigLIPEncoder
    return encoder(
        model,
        device=settings.query_embedding_device,
        cache_dir=Path.home() / ".cache" / "huggingface" / "hub",
        local_files_only=settings.query_embedding_offline,
    )


class EncoderService:
    def __init__(self, settings: Settings, model: ModelSettings, loader: Callable):
        self.settings, self.model, self.loader = settings, model, loader
        self.encoder = None
        self.ready = False
        self.lock = threading.Lock()

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not self.lock.acquire(blocking=False):
            raise HTTPException(429, "Encoder is busy. Retry later.", headers={"Retry-After": "1"})
        try:
            if self.encoder is None:
                self.encoder = self.loader(self.settings, self.model)
                check_encoder(self.model, self.encoder)
            # The legacy HTTP client may already add E5's query prefix. E5.encode
            # owns it; remove at most one wire prefix so it is never applied twice.
            if self.settings.query_embedding_role == "text":
                texts = [text.removeprefix("query: ") for text in texts]
            vectors = self.encoder.encode(texts)
            if len(vectors) != len(texts):
                raise EmbeddingError("Wrong embedding count.")
            if any(isinstance(v, bool) for row in vectors for v in row):
                raise EmbeddingError("Invalid embedding value.")
            result = [normalize(row, self.model.dimensions) for row in vectors]
            self.ready = True
            return result
        except Exception as error:
            self.encoder = None
            self.ready = False
            logging.warning("Query encoder failed (%s).", type(error).__name__)
            raise HTTPException(
                503, "Query encoder unavailable. Check its configuration/cache."
            ) from None
        finally:
            self.lock.release()


def create_app(settings: Settings | None = None, *, loader: Callable = load_encoder) -> FastAPI:
    settings = settings or Settings(_env_file=None)
    model = model_settings(settings)
    service = EncoderService(settings, model, loader)
    key = getattr(
        settings, f"query_{settings.query_embedding_role}_embedding_api_key"
    ).get_secret_value()
    app = FastAPI(title="RecallCam query embeddings", docs_url=None, redoc_url=None)
    app.state.encoder_service = service

    def authorize(authorization: str | None = Header(default=None)) -> None:
        if key and not secrets.compare_digest(
            (authorization or "").encode(), f"Bearer {key}".encode()
        ):
            raise HTTPException(401, "Invalid service credential.")

    def identity() -> dict:
        return {
            "model": model.model_id,
            "model_version": model.model_version,
            "embedding_space": model.embedding_space,
            "dimensions": model.dimensions,
        }

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", dependencies=[Depends(authorize)])
    def ready():
        if not service.ready:
            raise HTTPException(503, "Encoder has not completed a request yet.")
        return {"status": "ok", **identity()}

    @app.get("/v1/models", dependencies=[Depends(authorize)])
    def models():
        return {"object": "list", "data": [{"id": model.model_id, **identity()}]}

    @app.post("/v1/embeddings", dependencies=[Depends(authorize)])
    async def embeddings(request: Request):
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > MAX_BODY:
                raise HTTPException(413, "Embedding request is too large.")
        try:
            parsed = EmbeddingRequest.model_validate(json.loads(body))
        except ValueError:
            raise HTTPException(422, "Invalid embedding request.") from None
        if parsed.model != model.model_id:
            raise HTTPException(404, "Model is not served by this encoder.")
        if parsed.dimensions is not None and parsed.dimensions != model.dimensions:
            raise HTTPException(
                422, "Requested dimensions differ from the indexed embedding space."
            )
        texts = [parsed.input] if isinstance(parsed.input, str) else parsed.input
        if any(not text.strip() for text in texts):
            raise HTTPException(422, "Input text must not be blank.")
        vectors = await run_in_threadpool(service.encode, texts)
        return {
            "object": "list",
            **identity(),
            "data": [
                {"object": "embedding", "index": index, "embedding": row}
                for index, row in enumerate(vectors)
            ],
        }

    return app
