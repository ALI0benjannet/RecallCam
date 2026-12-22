"""In-process multilingual E5 text encoder for captions, summaries and their queries (P13).

Needs the optional `embeddings` extra. E5 expects a role prefix: indexed texts are
`passage: ...`, searches are `query: ...`. Vectors are the attention-masked mean of the
last hidden state, L2-normalized. `model_version` is the pinned Hugging Face revision.
"""

from pathlib import Path
from typing import Any

from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.embeddings.siglip import resolve_device
from recallcam_shared.embeddings.vectors import EmbeddingError, normalize

DEFAULT_MODEL = "intfloat/multilingual-e5-base"
MAX_TOKENS = 512


def _runtime() -> tuple[Any, Any, Any]:
    try:
        import torch
        from transformers import AutoModel, AutoTokenizer
    except ImportError as error:
        raise EmbeddingError(
            'E5 needs the optional embeddings dependencies: pip install -e ".[embeddings]"'
        ) from error
    return torch, AutoModel, AutoTokenizer


class E5Encoder:
    """Implements the P13 `PassageEncoder` and the R03 `TextEncoder` protocols."""

    def __init__(
        self,
        settings: ModelSettings,
        device: str = "auto",
        cache_dir: Path | None = None,
        local_files_only: bool = False,
    ) -> None:
        if not settings.embedding_space or not settings.dimensions:
            raise EmbeddingError("Embedding models require a space and dimension.")
        torch, auto_model, auto_tokenizer = _runtime()
        self._torch = torch
        self.model = settings.model_id
        self.model_version = settings.model_version
        self.embedding_space = settings.embedding_space
        self.dimensions = settings.dimensions
        self.device = resolve_device(device, torch)
        options = {"revision": settings.model_version, "cache_dir": cache_dir}
        if local_files_only:
            options["local_files_only"] = True
        self._tokenizer = auto_tokenizer.from_pretrained(settings.model_id, **options)
        self._model = auto_model.from_pretrained(settings.model_id, **options)
        self._model.to(self.device).eval()

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Search queries."""
        return self._embed([f"query: {text}" for text in texts])

    def encode_passages(self, texts: list[str]) -> list[list[float]]:
        """Indexed captions and summaries."""
        return self._embed([f"passage: {text}" for text in texts])

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        inputs = self._tokenizer(
            texts, padding=True, truncation=True, max_length=MAX_TOKENS, return_tensors="pt"
        ).to(self.device)
        with self._torch.inference_mode():
            hidden = self._model(**inputs).last_hidden_state
        mask = inputs["attention_mask"].unsqueeze(-1).to(hidden.dtype)
        pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1)
        rows = pooled.float().cpu().tolist()
        if len(rows) != len(texts):
            raise EmbeddingError(f"Encoder returned {len(rows)} vectors for {len(texts)} inputs.")
        return [normalize(row, self.dimensions) for row in rows]
