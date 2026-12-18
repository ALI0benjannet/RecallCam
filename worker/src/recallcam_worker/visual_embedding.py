"""P10 visual embeddings of retained keyframes, pooled per chunk. Live registration pending.

Inputs are P06/P09 final chunks, their `FrameSelection` and the selected frame images.
Each frame is encoded once, even when overlapping chunks share it. Frame vectors are
kept next to the pooled chunk vector so later grounding can reuse them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.enums import EmbeddingType
from recallcam_shared.contracts.preparation import Chunk, FrameReference
from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.embeddings.vectors import (
    EmbeddingError,
    Pooling,
    check_encoder,
    collection_name,
    normalize,
    pool,
)

PRODUCER = "p10-visual/0.1"
EMBEDDING_NAMESPACE = uuid5(NAMESPACE_URL, "recallcam:p10:visual")


class VisualInputError(ValueError):
    pass


class ImageEncoder(Protocol):
    model: str
    model_version: str
    embedding_space: str
    dimensions: int

    def encode_images(self, images: Sequence[Path]) -> list[list[float]]: ...


@dataclass(frozen=True)
class VisualFrame:
    reference: FrameReference
    image: Path


@dataclass(frozen=True)
class VisualInputs:
    chunk: Chunk
    selection: FrameSelection
    frames: Sequence[VisualFrame]


@dataclass(frozen=True)
class FrameVector:
    frame_id: UUID
    t: float
    t_abs: datetime
    vector: list[float]


@dataclass(frozen=True)
class ChunkVisualEmbedding:
    reference: EmbeddingReference
    vector: list[float]
    frames: tuple[FrameVector, ...]


def _scope(record) -> tuple:
    return record.video_id, record.camera_id, record.index_revision_id


def ordered_frames(inputs: VisualInputs) -> list[VisualFrame]:
    """Exactly the selected visual frames of one final chunk, in time order."""
    chunk, selection = inputs.chunk, inputs.selection
    if (
        chunk.boundary_status != "final"
        or _scope(chunk) != _scope(selection)
        or chunk.chunk_id != selection.chunk_id
    ):
        raise VisualInputError("Visual embeddings require matching final chunk and selection.")
    frames = sorted(inputs.frames, key=lambda f: (f.reference.t, str(f.reference.frame_id)))
    ids = [frame.reference.frame_id for frame in frames]
    if len(ids) != len(set(ids)) or set(ids) != set(selection.visual_frame_ids):
        raise VisualInputError(f"{chunk.chunk_id}: supply exactly the selected visual frames.")
    for frame in frames:
        reference = frame.reference
        if _scope(reference) != _scope(chunk):
            raise VisualInputError(f"Frame {reference.frame_id} belongs to another recording.")
        if not chunk.t_start <= reference.t <= chunk.t_end:
            raise VisualInputError(f"Frame {reference.frame_id} lies outside {chunk.chunk_id}.")
    return frames


def embedding_id(chunk: Chunk, settings: ModelSettings, pooling: Pooling) -> UUID:
    """Stable across replays of the same chunk, model, version, space and pooling."""
    key = (
        f"{chunk.index_revision_id}/{chunk.chunk_id}/{settings.model_id}@"
        f"{settings.model_version}/{settings.embedding_space}/{pooling}"
    )
    return uuid5(EMBEDDING_NAMESPACE, key)


def embed_chunks(
    inputs: Sequence[VisualInputs],
    encoder: ImageEncoder,
    settings: ModelSettings,
    *,
    pooling: Pooling = "mean",
    batch_size: int = 1,
) -> list[ChunkVisualEmbedding]:
    check_encoder(settings, encoder)
    if batch_size < 1:
        raise VisualInputError("Batch size must be at least 1.")
    dimensions = encoder.dimensions
    planned = [(item.chunk, ordered_frames(item)) for item in inputs]

    unique: dict[UUID, VisualFrame] = {}
    for _, frames in planned:
        for frame in frames:
            known = unique.setdefault(frame.reference.frame_id, frame)
            if known.reference != frame.reference:
                raise VisualInputError(f"Frame {frame.reference.frame_id} differs between chunks.")
    order = list(unique.values())
    vectors: dict[UUID, list[float]] = {}
    for start in range(0, len(order), batch_size):
        batch = order[start : start + batch_size]
        encoded = encoder.encode_images([frame.image for frame in batch])
        if len(encoded) != len(batch):
            raise EmbeddingError(f"Encoder returned {len(encoded)} vectors for {len(batch)}.")
        for frame, vector in zip(batch, encoded, strict=True):
            vectors[frame.reference.frame_id] = normalize(vector, dimensions)

    collection = collection_name(EmbeddingType.VISUAL, settings.embedding_space)
    results = []
    for chunk, frames in planned:
        frame_vectors = tuple(
            FrameVector(ref.frame_id, ref.t, ref.t_abs, vectors[ref.frame_id])
            for ref in (frame.reference for frame in frames)
        )
        identifier = embedding_id(chunk, settings, pooling)
        reference = EmbeddingReference(
            producer_version=PRODUCER,
            video_id=chunk.video_id,
            camera_id=chunk.camera_id,
            index_revision_id=chunk.index_revision_id,
            t_start=chunk.t_start,
            t_end=chunk.t_end,
            t_start_abs=chunk.t_start_abs,
            t_end_abs=chunk.t_end_abs,
            embedding_id=identifier,
            embedding_type=EmbeddingType.VISUAL,
            chunk_id=chunk.chunk_id,
            collection=collection,
            point_id=identifier,
            model=settings.model_id,
            model_version=settings.model_version,
            embedding_space=settings.embedding_space,
            dimensions=dimensions,
            pooling=pooling,
        )
        pooled = pool([frame.vector for frame in frame_vectors], pooling, dimensions)
        results.append(ChunkVisualEmbedding(reference, pooled, frame_vectors))
    return results
