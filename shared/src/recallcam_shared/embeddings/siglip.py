"""In-process SigLIP image and text encoder sharing one embedding space (P10, P13 queries).

Needs the optional `embeddings` extra (torch, transformers, Pillow, sentencepiece).
`model_version` is the Hugging Face revision to load: pin it to a commit hash so a
resumed job or a query never silently uses different weights.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.embeddings.vectors import EmbeddingError, normalize

DEFAULT_MODEL = "google/siglip-base-patch16-256-multilingual"
# SigLIP was trained on text padded to 64 tokens; other padding degrades similarity.
TEXT_TOKENS = 64


def resolve_device(preference: str, torch: Any) -> str:
    """Explicit `EMBEDDING_DEVICE` wins; `auto` picks CUDA, then Apple MPS, then CPU."""
    if preference == "auto":
        if torch.cuda.is_available():
            return "cuda"
        mps = getattr(torch.backends, "mps", None)
        return "mps" if mps is not None and mps.is_available() else "cpu"
    if preference == "cuda" and not torch.cuda.is_available():
        raise EmbeddingError("EMBEDDING_DEVICE=cuda but CUDA is unavailable.")
    if preference == "mps":
        mps = getattr(torch.backends, "mps", None)
        if mps is None or not mps.is_available():
            raise EmbeddingError("EMBEDDING_DEVICE=mps but MPS is unavailable.")
    if preference not in ("cpu", "cuda", "mps"):
        raise EmbeddingError(f"Unknown embedding device {preference!r}.")
    return preference


def _runtime() -> tuple[Any, Any, Any]:
    try:
        import torch
        from PIL import Image
        from transformers import AutoModel, AutoProcessor
    except ImportError as error:
        raise EmbeddingError(
            "SigLIP needs the optional embeddings dependencies: " 'pip install -e ".[embeddings]"'
        ) from error
    return torch, Image, (AutoModel, AutoProcessor)


class SigLIPEncoder:
    """Implements the P10 `ImageEncoder` and the R03 `TextEncoder` protocols."""

    def __init__(
        self,
        settings: ModelSettings,
        device: str = "auto",
        cache_dir: Path | None = None,
        local_files_only: bool = False,
    ) -> None:
        if not settings.embedding_space or not settings.dimensions:
            raise EmbeddingError("Embedding models require a space and dimension.")
        torch, image, (auto_model, auto_processor) = _runtime()
        self._torch, self._image = torch, image
        self.model = settings.model_id
        self.model_version = settings.model_version
        self.embedding_space = settings.embedding_space
        self.dimensions = settings.dimensions
        self.device = resolve_device(device, torch)
        options = {"revision": settings.model_version, "cache_dir": cache_dir}
        if local_files_only:
            options["local_files_only"] = True
        # The slow processor is the one the revision ships; pin it so a transformers
        # upgrade cannot change preprocessing, and so vectors, inside one space.
        self._processor = auto_processor.from_pretrained(
            settings.model_id, use_fast=False, **options
        )
        self._model = auto_model.from_pretrained(settings.model_id, **options)
        self._model.to(self.device).eval()
        # SigLIP's trained sigmoid head: P(match) = sigmoid(logit_scale * cos + logit_bias).
        scale, bias = getattr(self._model, "logit_scale", None), getattr(
            self._model, "logit_bias", None
        )
        self.logit_scale = float(scale.exp().item()) if scale is not None else None
        self.logit_bias = float(bias.item()) if bias is not None else None

    def encode_images(self, images: Sequence[Path]) -> list[list[float]]:
        if not images:
            return []
        pictures = []
        for path in images:
            with self._image.open(path) as picture:
                pictures.append(picture.convert("RGB"))
        inputs = self._processor(images=pictures, return_tensors="pt").to(self.device)
        with self._torch.inference_mode():
            features = self._model.get_image_features(**inputs)
        return self._vectors(features, len(images))

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        inputs = self._processor(
            text=texts,
            padding="max_length",
            max_length=TEXT_TOKENS,
            truncation=True,
            return_tensors="pt",
        ).to(self.device)
        with self._torch.inference_mode():
            features = self._model.get_text_features(**inputs)
        return self._vectors(features, len(texts))

    def _vectors(self, features: Any, expected: int) -> list[list[float]]:
        rows = features.float().cpu().tolist()
        if len(rows) != expected:
            raise EmbeddingError(f"Encoder returned {len(rows)} vectors for {expected} inputs.")
        return [normalize(row, self.dimensions) for row in rows]
