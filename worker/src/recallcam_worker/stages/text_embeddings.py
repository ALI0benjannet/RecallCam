"""P13 stage: write visual, caption, summary and BM25 entries in checkpointed batches.

Not registered in `STAGES` yet: `sources` needs the stored P06-P12 outputs, and live
admission needs every stage plus P15 publication. Each batch upserts stable point IDs
to Qdrant, then records them in an object-storage manifest that P14 validates.
"""

import json
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.embeddings.vectors import check_encoder, collection_name
from recallcam_shared.indexes.qdrant import LEXICAL_COLLECTION, IndexPoint
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.text_indexing import (
    PRODUCER,
    IndexBatch,
    IndexInputs,
    PassageEncoder,
    check_inputs,
    chunk_payload,
    index_chunks,
    index_summaries,
    text_collections,
)


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...


class IndexWriter(Protocol):
    def ensure_dense(
        self, collection: str, *, embedding_space: str, dimensions: int, model: str, version: str
    ) -> None: ...

    def ensure_lexical(self, collection: str = LEXICAL_COLLECTION) -> None: ...

    def upsert(self, collection: str, points: Sequence[IndexPoint]) -> None: ...


def ensure_collections(index: IndexWriter, config: ProcessingConfig) -> None:
    visual, text = config.visual_embedding_model, config.text_embedding_model
    targets = [(collection_name("visual", visual.embedding_space), visual)]
    targets += [(name, text) for name in text_collections(text)]
    for name, model in targets:
        index.ensure_dense(
            name,
            embedding_space=model.embedding_space,
            dimensions=model.dimensions,
            model=model.model_id,
            version=model.model_version,
        )
    index.ensure_lexical()


@dataclass
class TextIndexStage:
    sources: Callable[[JobContext], IndexInputs]
    encoder: PassageEncoder
    index: IndexWriter
    storage: ObjectStorage
    chunks_per_batch: int = 64
    summaries_per_batch: int = 64

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        if self.chunks_per_batch < 1 or self.summaries_per_batch < 1:
            raise ValueError("Batch sizes must be at least 1.")
        config = writer.settings
        check_encoder(config.text_embedding_model, self.encoder)
        inputs = self.sources(context)
        scope = (context.video_id, context.camera_id, context.index_revision_id)
        chunks = check_inputs(inputs, scope)
        summaries = sorted(inputs.summaries, key=lambda s: (s.t_start, s.level, str(s.summary_id)))
        payloads = {s.chunk.chunk_id: chunk_payload(s) for s in chunks}

        # (items in the batch, how to build it): chunk batches first, then summaries.
        plan: list[tuple[int, Callable[[], IndexBatch]]] = []
        for start in range(0, len(chunks), self.chunks_per_batch):
            part = chunks[start : start + self.chunks_per_batch]
            plan.append((len(part), lambda part=part: index_chunks(part, self.encoder, config)))
        for start in range(0, len(summaries), self.summaries_per_batch):
            part = summaries[start : start + self.summaries_per_batch]
            plan.append(
                (len(part), lambda part=part: index_summaries(part, payloads, self.encoder, config))
            )

        ensure_collections(self.index, config)
        done = writer.checkpoint.batch_index + 1 if writer.checkpoint else 0
        total = len(chunks) + len(summaries)
        processed = sum(size for size, _ in plan[:done])
        for index in range(done, len(plan)):
            size, build = plan[index]
            batch = build()
            for collection, points in sorted(batch.points.items()):
                self.index.upsert(collection, points)
            manifest = self._manifest(context, index, len(plan), batch)
            processed += size
            writer.save(index, manifest, processed=processed, total=total, unit="records")

    def _manifest(
        self, context: JobContext, index: int, count: int, batch: IndexBatch
    ) -> StorageReference:
        # Under videos/{id}/, so recording deletion already removes it.
        reference = StorageReference(
            bucket=context.source.bucket,
            key=(
                f"videos/{context.video_id}/indexes/{context.index_revision_id}"
                f"/text_embeddings/{index:06d}.json"
            ),
            content_type="application/json",
        )
        document = {
            "producer_version": PRODUCER,
            "batch_index": index,
            "batch_count": count,
            "points": {
                collection: [str(point.point_id) for point in points]
                for collection, points in sorted(batch.points.items())
            },
            "references": [r.model_dump(mode="json") for r in batch.references],
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "text_embeddings.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            self.storage.upload(path, reference.bucket, reference.key, reference.content_type)
        return reference


def load_manifest(path: Path) -> dict:
    """Point IDs per collection and the caption/summary references of one batch."""
    return json.loads(path.read_text(encoding="utf-8"))
