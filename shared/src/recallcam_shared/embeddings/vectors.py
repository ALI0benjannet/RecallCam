"""Vector checks, normalization, pooling and collection naming shared by writers and readers."""

import math
import re
from collections.abc import Sequence
from typing import Literal, Protocol

from recallcam_shared.contracts.processing_config import ModelSettings

Pooling = Literal["mean", "max"]
POOLINGS: tuple[Pooling, ...] = ("mean", "max")


class EmbeddingError(ValueError):
    pass


class EncoderIdentity(Protocol):
    model: str
    model_version: str
    embedding_space: str
    dimensions: int


def check_encoder(settings: ModelSettings, encoder: EncoderIdentity) -> None:
    """The loaded encoder must be the one the job's configuration snapshot names."""
    expected = (settings.model_id, settings.model_version, settings.embedding_space)
    actual = (encoder.model, encoder.model_version, encoder.embedding_space)
    if expected != actual or settings.dimensions != encoder.dimensions:
        raise EmbeddingError(
            f"Encoder {actual} with {encoder.dimensions} dimensions does not match the "
            f"configured {expected} with {settings.dimensions} dimensions."
        )


def normalize(vector: Sequence[float], dimensions: int) -> list[float]:
    """Unit L2 norm, so dot product equals cosine similarity in every collection."""
    if len(vector) != dimensions:
        raise EmbeddingError(f"Expected {dimensions} dimensions, got {len(vector)}.")
    values = [float(value) for value in vector]
    if not all(math.isfinite(value) for value in values):
        raise EmbeddingError("Vector contains a non-finite value.")
    norm = math.sqrt(math.fsum(value * value for value in values))
    if norm == 0:
        raise EmbeddingError("Vector has zero norm.")
    return [value / norm for value in values]


def pool(vectors: Sequence[Sequence[float]], method: Pooling, dimensions: int) -> list[float]:
    """Pool unit vectors per dimension, then renormalize."""
    if method not in POOLINGS:
        raise EmbeddingError(f"Unknown pooling {method!r}.")
    if not vectors:
        raise EmbeddingError("Pooling needs at least one vector.")
    rows = [normalize(vector, dimensions) for vector in vectors]
    columns = list(zip(*rows, strict=True))
    if method == "mean":
        pooled = [math.fsum(column) / len(rows) for column in columns]
    else:
        pooled = [max(column) for column in columns]
    return normalize(pooled, dimensions)


def collection_name(kind: str, embedding_space: str) -> str:
    """One collection per kind and embedding space; a new space never mixes with an old one.

    Proposal for P13: names are lowercase letters, digits and underscores.
    """
    slug = re.sub(r"[^a-z0-9]+", "_", f"{kind}__{embedding_space}".lower()).strip("_")
    if not slug or len(slug) > 255:
        raise EmbeddingError("Invalid collection name.")
    return slug
