"""Qdrant collections for P13 writes and R03 reads, over the Qdrant REST API.

Dense collections hold one embedding space each, recorded in the collection metadata.
The lexical collection holds BM25 sparse vectors with Qdrant's IDF modifier. Every point
payload is a P01 `IndexPayload` plus provenance, with indexed scope fields so camera,
revision, time and kind are always applied as hard filters.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import httpx

from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.indexes.lexical import LEXICAL_VERSION, SparseVector, query_vector
from recallcam_shared.settings import Settings

DENSE = "dense"
SPARSE = "bm25"
LEXICAL_COLLECTION = f"lexical_{LEXICAL_VERSION.replace('-', '_')}"
KEYWORD_FIELDS = ("video_id", "camera_id", "index_revision_id", "chunk_id", "kind")
DATETIME_FIELDS = ("t_start_abs", "t_end_abs")
_PAYLOAD_FIELDS = frozenset(IndexPayload.model_fields)
UPSERT_BATCH = 256


class QdrantError(RuntimeError):
    pass


class Scope(Protocol):
    camera_ids: frozenset[UUID]
    revision_ids: frozenset[UUID]
    t_start_abs: datetime | None
    t_end_abs: datetime | None


class Filter(Protocol):
    """Structurally the R03 `PayloadFilter`; the shared package cannot import the backend."""

    scope: Scope
    kind: str


@dataclass(frozen=True)
class IndexPoint:
    point_id: UUID
    payload: IndexPayload
    dense: list[float] | None = None
    sparse: SparseVector | None = None
    provenance: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return "summary" if self.payload.summary_id is not None else "chunk"

    def as_json(self) -> dict[str, Any]:
        vector: dict[str, Any] = {}
        if self.dense is not None:
            vector[DENSE] = self.dense
        if self.sparse is not None:
            vector[SPARSE] = self.sparse.as_json()
        payload = self.payload.model_dump(mode="json") | self.provenance | {"kind": self.kind}
        return {"id": str(self.point_id), "vector": vector, "payload": payload}


def payload_from(stored: dict[str, Any]) -> IndexPayload:
    return IndexPayload.model_validate({k: v for k, v in stored.items() if k in _PAYLOAD_FIELDS})


def scope_filter(flt: Filter) -> dict[str, Any] | None:
    """Qdrant filter for a search scope, or None when nothing is searchable."""
    scope = flt.scope
    if not scope.camera_ids or not scope.revision_ids:
        return None
    must: list[dict[str, Any]] = [
        {"key": "camera_id", "match": {"any": sorted(str(c) for c in scope.camera_ids)}},
        {"key": "index_revision_id", "match": {"any": sorted(str(r) for r in scope.revision_ids)}},
        {"key": "kind", "match": {"value": flt.kind}},
    ]
    if scope.t_end_abs is not None:
        must.append({"key": "t_start_abs", "range": {"lt": scope.t_end_abs.isoformat()}})
    if scope.t_start_abs is not None:
        must.append({"key": "t_end_abs", "range": {"gt": scope.t_start_abs.isoformat()}})
    return {"must": must}


class QdrantIndex:
    """Writer (P13) and reader (R03 `VectorIndex`) for dense collections and BM25."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings, timeout: float = 30) -> "QdrantIndex":
        headers = {}
        if key := settings.qdrant_api_key.get_secret_value():
            headers["api-key"] = key
        base = str(settings.qdrant_url).rstrip("/")
        return cls(httpx.Client(base_url=base, headers=headers, timeout=timeout))

    def _call(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise QdrantError(f"Qdrant is unreachable: {type(error).__name__}.") from error
        if response.status_code >= 400:
            raise QdrantError(f"Qdrant {method} {path} failed with HTTP {response.status_code}.")
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("Invalid response")
            return body
        except ValueError:
            raise QdrantError("Qdrant returned an invalid response.") from None

    def close(self) -> None:
        self._client.close()

    def _exists(self, collection: str) -> bool:
        result = self._call("GET", f"/collections/{collection}/exists").get("result")
        if not isinstance(result, dict) or type(result.get("exists")) is not bool:
            raise QdrantError("Qdrant collection existence could not be confirmed.")
        return result["exists"]

    def _metadata(self, collection: str) -> dict[str, Any]:
        result = self._call("GET", f"/collections/{collection}")["result"]
        return result.get("config", {}).get("metadata") or {}

    def _create(self, collection: str, body: dict[str, Any]) -> None:
        self._call("PUT", f"/collections/{collection}", json=body)
        for name in KEYWORD_FIELDS:
            schema = {"field_name": name, "field_schema": "keyword"}
            self._call("PUT", f"/collections/{collection}/index?wait=true", json=schema)
        for name in DATETIME_FIELDS:
            schema = {"field_name": name, "field_schema": "datetime"}
            self._call("PUT", f"/collections/{collection}/index?wait=true", json=schema)

    def ensure_dense(
        self, collection: str, *, embedding_space: str, dimensions: int, model: str, version: str
    ) -> None:
        expected = {
            "embedding_space": embedding_space,
            "dimensions": dimensions,
            "model": model,
            "model_version": version,
        }
        if not self._exists(collection):
            body = {
                "vectors": {DENSE: {"size": dimensions, "distance": "Cosine"}},
                "metadata": expected,
            }
            self._create(collection, body)
            return
        found = {key: self._metadata(collection).get(key) for key in expected}
        if found != expected:
            raise QdrantError(f"{collection} holds {found}, not {expected}.")

    def ensure_lexical(self, collection: str = LEXICAL_COLLECTION) -> None:
        if not self._exists(collection):
            body = {
                "vectors": {},
                "sparse_vectors": {SPARSE: {"modifier": "idf"}},
                "metadata": {"lexical_version": LEXICAL_VERSION},
            }
            self._create(collection, body)
        elif self._metadata(collection).get("lexical_version") != LEXICAL_VERSION:
            raise QdrantError(f"{collection} uses another lexical version.")

    def upsert(self, collection: str, points: Sequence[IndexPoint]) -> None:
        for start in range(0, len(points), UPSERT_BATCH):
            batch = [point.as_json() for point in points[start : start + UPSERT_BATCH]]
            self._call("PUT", f"/collections/{collection}/points?wait=true", json={"points": batch})

    def count(self, collection: str, revision_id: UUID) -> int:
        if not self._exists(collection):
            return 0
        body = {
            "exact": True,
            "filter": {
                "must": [{"key": "index_revision_id", "match": {"value": str(revision_id)}}]
            },
        }
        return self._call("POST", f"/collections/{collection}/points/count", json=body)["result"][
            "count"
        ]

    def retrieve(self, collection: str, point_ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
        """Stored payloads and vectors by point ID, for P14 validation. Missing IDs are absent."""
        found: dict[UUID, dict[str, Any]] = {}
        if not point_ids or not self._exists(collection):
            return found
        ids = [str(p) for p in point_ids]
        for start in range(0, len(ids), UPSERT_BATCH):
            body = {
                "ids": ids[start : start + UPSERT_BATCH],
                "with_payload": True,
                "with_vector": True,
            }
            for item in self._call("POST", f"/collections/{collection}/points", json=body)[
                "result"
            ]:
                found[UUID(item["id"])] = item
        return found

    def chunk_payload(
        self, collection: str, video_id: UUID, revision_id: UUID, chunk_id: str
    ) -> IndexPayload | None:
        """The stored payload of one chunk of a revision, or None when it is not indexed."""
        if not self._exists(collection):
            return None
        body = {
            "filter": {
                "must": [
                    {"key": "video_id", "match": {"value": str(video_id)}},
                    {"key": "index_revision_id", "match": {"value": str(revision_id)}},
                    {"key": "chunk_id", "match": {"value": chunk_id}},
                    {"key": "kind", "match": {"value": "chunk"}},
                ]
            },
            "limit": 1,
            "with_payload": True,
            "with_vector": False,
        }
        points = self._call("POST", f"/collections/{collection}/points/scroll", json=body)
        found = points["result"]["points"]
        return payload_from(found[0]["payload"]) if found else None

    def delete(self, collection: str, *, video_id: UUID, revision_id: UUID | None = None) -> None:
        """Remove a recording's points, or only one of its revisions."""
        must = [{"key": "video_id", "match": {"value": str(video_id)}}]
        if revision_id is not None:
            must.append({"key": "index_revision_id", "match": {"value": str(revision_id)}})
        if self._exists(collection):
            body = {"filter": {"must": must}}
            result = self._call(
                "POST", f"/collections/{collection}/points/delete?wait=true", json=body
            ).get("result")
            if not isinstance(result, dict) or result.get("status") != "completed":
                raise QdrantError("Qdrant deletion completion could not be confirmed.")

    # --- R03 VectorIndex -------------------------------------------------------------

    def embedding_space(self, collection: str) -> str:
        space = self._metadata(collection).get("embedding_space")
        if not space:
            raise QdrantError(f"{collection} records no embedding space.")
        return space

    def search(
        self, collection: str, vector: list[float], flt: Filter, limit: int
    ) -> list[tuple[IndexPayload, float]]:
        return self._query(collection, vector, DENSE, flt, limit)

    def _query(self, collection, query, using, flt, limit) -> list[tuple[IndexPayload, float]]:
        qdrant_filter = scope_filter(flt)
        if qdrant_filter is None or limit < 1:
            return []
        body = {
            "query": query,
            "using": using,
            "filter": qdrant_filter,
            "limit": limit,
            "with_payload": True,
        }
        points = self._call("POST", f"/collections/{collection}/points/query", json=body)
        return [(payload_from(p["payload"]), p["score"]) for p in points["result"]["points"]]


def qdrant_chunk_lookup(
    index: QdrantIndex, collections: Sequence[str]
) -> Callable[[UUID, UUID, str], IndexPayload | None]:
    """R03 `ChunkLookup` over P13 chunk points, so `PostgresEventStore` groups events by the
    chunk holding their instant without a PostgreSQL chunk table. Collections are tried in
    order; the visual collection holds every final chunk, captions only captioned ones."""
    names = tuple(collections)
    if not names:
        raise ValueError("A chunk lookup needs at least one collection.")

    def lookup(video_id: UUID, revision_id: UUID, chunk_id: str) -> IndexPayload | None:
        for name in names:
            payload = index.chunk_payload(name, video_id, revision_id, chunk_id)
            if payload is not None:
                return payload
        return None

    return lookup


class QdrantLexicalIndex:
    """R03 `LexicalIndex` over the BM25 sparse collection."""

    def __init__(self, index: QdrantIndex, collection: str = LEXICAL_COLLECTION) -> None:
        self._index = index
        self._collection = collection

    def search(self, text: str, flt: Filter, limit: int) -> list[tuple[IndexPayload, float]]:
        query = query_vector(text)
        if not query.indices:
            return []
        return self._index._query(self._collection, query.as_json(), SPARSE, flt, limit)
