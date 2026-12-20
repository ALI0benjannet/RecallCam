"""P10 stage: embed retained keyframes and pool them per chunk, in checkpointed batches.

Not registered in `STAGES` yet: `sources` needs the stored P06 frames and P09 selections,
and live admission needs every stage plus P15 publication. Vectors are written to
per-batch object-storage manifests that P13 upserts into the visual collection.
"""

import json
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.embeddings.vectors import Pooling
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.visual_embedding import (
    PRODUCER,
    ChunkVisualEmbedding,
    FrameVector,
    ImageEncoder,
    VisualInputError,
    VisualInputs,
    embed_chunks,
)


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...


@dataclass
class VisualEmbeddingStage:
    sources: Callable[[JobContext], Sequence[VisualInputs]]
    encoder: ImageEncoder
    storage: ObjectStorage
    chunks_per_batch: int = 32
    pooling: Pooling = "mean"

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        if self.chunks_per_batch < 1:
            raise VisualInputError("chunks_per_batch must be at least 1.")
        inputs = sorted(self.sources(context), key=lambda item: item.chunk.chunk_index)
        scope = (context.video_id, context.camera_id, context.index_revision_id)
        if not inputs:
            raise VisualInputError("No chunks to embed.")
        for item in inputs:
            chunk = item.chunk
            if (chunk.video_id, chunk.camera_id, chunk.index_revision_id) != scope:
                raise VisualInputError("Sources belong to another recording or revision.")
        if len({item.chunk.chunk_id for item in inputs}) != len(inputs):
            raise VisualInputError("Each chunk must appear once.")

        settings = writer.settings
        batches = [
            inputs[start : start + self.chunks_per_batch]
            for start in range(0, len(inputs), self.chunks_per_batch)
        ]
        done = writer.checkpoint.batch_index + 1 if writer.checkpoint else 0
        embedded = sum(len(batch) for batch in batches[:done])
        for index in range(done, len(batches)):
            results = embed_chunks(
                batches[index],
                self.encoder,
                settings.visual_embedding_model,
                pooling=self.pooling,
                batch_size=settings.batch_size,
            )
            manifest = self._manifest(context, index, len(batches), results)
            embedded += len(results)
            writer.save(index, manifest, processed=embedded, total=len(inputs), unit="chunks")

    def _manifest(
        self,
        context: JobContext,
        index: int,
        count: int,
        results: Sequence[ChunkVisualEmbedding],
    ) -> StorageReference:
        # Under videos/{id}/, so recording deletion already removes it.
        reference = StorageReference(
            bucket=context.source.bucket,
            key=(
                f"videos/{context.video_id}/indexes/{context.index_revision_id}"
                f"/visual_embeddings/{index:06d}.json"
            ),
            content_type="application/json",
        )
        document = {
            "producer_version": PRODUCER,
            "batch_index": index,
            "batch_count": count,
            "embeddings": [_dump(result) for result in results],
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "visual_embeddings.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            self.storage.upload(path, reference.bucket, reference.key, reference.content_type)
        return reference


def _dump(result: ChunkVisualEmbedding) -> dict[str, Any]:
    return {
        "reference": result.reference.model_dump(mode="json"),
        "vector": result.vector,
        "frames": [
            {
                "frame_id": str(frame.frame_id),
                "t": frame.t,
                "t_abs": frame.t_abs.isoformat(),
                "vector": frame.vector,
            }
            for frame in result.frames
        ],
    }


def load_manifest(path: Path) -> list[ChunkVisualEmbedding]:
    """Read a batch manifest back, for P13 indexing and R06 grounding."""
    return parse_manifest(json.loads(path.read_text(encoding="utf-8")))


def parse_manifest(document: dict) -> list[ChunkVisualEmbedding]:
    results = []
    for item in document["embeddings"]:
        reference = EmbeddingReference.model_validate(item["reference"])
        frames = tuple(
            FrameVector(
                UUID(frame["frame_id"]),
                frame["t"],
                datetime.fromisoformat(frame["t_abs"]),
                frame["vector"],
            )
            for frame in item["frames"]
        )
        if len(item["vector"]) != reference.dimensions:
            raise VisualInputError(f"{reference.chunk_id}: vector size differs from reference.")
        results.append(ChunkVisualEmbedding(reference, item["vector"], frames))
    return results
