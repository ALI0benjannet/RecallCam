"""P13 writes share the P03 video lock with P15 retirement and deletion."""

from dataclasses import dataclass

from recallcam_shared.indexes.qdrant import LEXICAL_COLLECTION, QdrantIndex
from recallcam_worker.pipeline import BatchWriter


@dataclass
class FencedIndex:
    index: QdrantIndex
    writer: BatchWriter

    def ensure_dense(self, collection: str, **kwargs) -> None:
        self.writer.index_write(collection, lambda: self.index.ensure_dense(collection, **kwargs))

    def ensure_lexical(self, collection: str = LEXICAL_COLLECTION) -> None:
        self.writer.index_write(collection, lambda: self.index.ensure_lexical(collection))

    def upsert(self, collection: str, points) -> None:
        self.writer.index_write(collection, lambda: self.index.upsert(collection, points))


@dataclass
class FencedStorage:
    storage: object
    writer: BatchWriter

    def __getattr__(self, name):
        return getattr(self.storage, name)

    def upload(self, path, bucket, key, content_type):
        self.writer.artifact_write(lambda: self.storage.upload(path, bucket, key, content_type))
