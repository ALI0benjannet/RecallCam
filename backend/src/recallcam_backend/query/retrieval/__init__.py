"""R03 hybrid retrieval over published, authorized index revisions."""

from recallcam_backend.query.retrieval.hybrid import (
    DenseRetriever,
    EmbeddingSpaceMismatch,
    EventRetriever,
    HybridSearch,
    LexicalRetriever,
    RetrievalResults,
    query_text,
)
from recallcam_backend.query.retrieval.models import PayloadFilter, RetrievalHit, SearchScope
from recallcam_backend.query.retrieval.ports import EventQuery, SequenceQuery, TrackQuery, TrackRef

__all__ = [
    "DenseRetriever",
    "EmbeddingSpaceMismatch",
    "EventQuery",
    "EventRetriever",
    "HybridSearch",
    "LexicalRetriever",
    "PayloadFilter",
    "RetrievalHit",
    "RetrievalResults",
    "SearchScope",
    "SequenceQuery",
    "TrackQuery",
    "TrackRef",
    "query_text",
]
