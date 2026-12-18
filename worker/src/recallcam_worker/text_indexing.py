"""P13 index entries: caption and summary vectors, BM25 entries and visual points.

Inputs are final chunks with their P10 visual embedding, P11 caption (or an explicit
skip), P08 tracks and events, and P12 summaries. Every point carries a P01
`IndexPayload` so R03/R04 filters apply. Point IDs are stable, so a replay overwrites.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.enums import EmbeddingType
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.embeddings.vectors import (
    EmbeddingError,
    check_encoder,
    collection_name,
    normalize,
)
from recallcam_shared.indexes.lexical import document_vector
from recallcam_shared.indexes.qdrant import LEXICAL_COLLECTION, IndexPoint
from recallcam_worker.visual_embedding import ChunkVisualEmbedding

PRODUCER = "p13-index/0.1"
NAMESPACE = uuid5(NAMESPACE_URL, "recallcam:p13")


class IndexInputError(ValueError):
    pass


class PassageEncoder(Protocol):
    model: str
    model_version: str
    embedding_space: str
    dimensions: int

    def encode_passages(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class ChunkSources:
    chunk: Chunk
    visual: ChunkVisualEmbedding
    caption: Caption | None = None
    tracks: Sequence[Track] = ()
    events: Sequence[Event] = ()


@dataclass(frozen=True)
class IndexInputs:
    chunks: Sequence[ChunkSources]
    summaries: Sequence[Summary] = ()


@dataclass
class IndexBatch:
    points: dict[str, list[IndexPoint]] = field(default_factory=dict)
    references: list[EmbeddingReference] = field(default_factory=list)

    def add(self, collection: str, point: IndexPoint) -> None:
        self.points.setdefault(collection, []).append(point)


def _scope(record) -> tuple:
    return record.video_id, record.camera_id, record.index_revision_id


def _time(record) -> tuple:
    return record.t_start, record.t_end, record.t_start_abs, record.t_end_abs


def text_collections(settings: ModelSettings) -> tuple[str, str]:
    return (
        collection_name(EmbeddingType.CAPTION, settings.embedding_space),
        collection_name(EmbeddingType.SUMMARY, settings.embedding_space),
    )


def text_embedding_id(source_id: UUID, settings: ModelSettings) -> UUID:
    key = f"{source_id}/{settings.model_id}@{settings.model_version}/{settings.embedding_space}"
    return uuid5(NAMESPACE, key)


def lexical_point_id(source_id: UUID) -> UUID:
    return uuid5(NAMESPACE, f"{LEXICAL_COLLECTION}/{source_id}")


def chunk_payload(source: ChunkSources) -> IndexPayload:
    """Filterable facts of one chunk: object classes, event types, zones and colours."""
    chunk = source.chunk
    tracks = [t for t in source.tracks if t.t_start < chunk.t_end and t.t_end > chunk.t_start]
    events = [e for e in source.events if chunk.chunk_id in e.chunk_ids]
    objects, colours = set(), set()
    for track in tracks:
        objects.add(track.object_class)
        attributes = track.attributes
        colours.update(c for c in (attributes.upper_colour, attributes.lower_colour) if c)
        colours.update(c for c in (attributes.colour,) if c)
        for carried in attributes.carried:
            objects.add(carried.object_class)
            colours.update(c for c in (carried.colour,) if c)
    return IndexPayload(
        producer_version=PRODUCER,
        video_id=chunk.video_id,
        camera_id=chunk.camera_id,
        index_revision_id=chunk.index_revision_id,
        t_start=chunk.t_start,
        t_end=chunk.t_end,
        t_start_abs=chunk.t_start_abs,
        t_end_abs=chunk.t_end_abs,
        chunk_id=chunk.chunk_id,
        objects=sorted(objects),
        event_types=sorted({e.event_type for e in events}),
        zone_ids=sorted({e.zone_id for e in events if e.zone_id}, key=str),
        colours=sorted(colours),
    )


def summary_payload(summary: Summary, chunks: Mapping[str, IndexPayload]) -> IndexPayload:
    """A summary covers its child chunks; filters use the union of their facts."""
    missing = [c for c in summary.child_chunk_ids if c not in chunks]
    if missing:
        raise IndexInputError(f"Summary {summary.summary_id} cites unknown chunks.")
    children = [chunks[c] for c in summary.child_chunk_ids]
    return IndexPayload(
        producer_version=PRODUCER,
        video_id=summary.video_id,
        camera_id=summary.camera_id,
        index_revision_id=summary.index_revision_id,
        t_start=summary.t_start,
        t_end=summary.t_end,
        t_start_abs=summary.t_start_abs,
        t_end_abs=summary.t_end_abs,
        summary_id=summary.summary_id,
        child_chunk_ids=list(summary.child_chunk_ids),
        objects=sorted({o for c in children for o in c.objects}),
        event_types=sorted({e for c in children for e in c.event_types}),
        zone_ids=sorted({z for c in children for z in c.zone_ids}, key=str),
        colours=sorted({o for c in children for o in c.colours}),
    )


def check_chunk(source: ChunkSources, visual: ModelSettings) -> None:
    chunk, reference = source.chunk, source.visual.reference
    if chunk.boundary_status != "final":
        raise IndexInputError(f"{chunk.chunk_id} is not final.")
    if (
        reference.chunk_id != chunk.chunk_id
        or _scope(reference) != _scope(chunk)
        or _time(reference) != _time(chunk)
    ):
        raise IndexInputError(f"{chunk.chunk_id}: visual embedding belongs to another chunk.")
    identity = (reference.model, reference.model_version, reference.embedding_space)
    if identity != (visual.model_id, visual.model_version, visual.embedding_space):
        raise IndexInputError(f"{chunk.chunk_id}: visual model differs from the configuration.")
    caption = source.caption
    if caption is not None and (
        caption.chunk_id != chunk.chunk_id
        or _scope(caption) != _scope(chunk)
        or _time(caption) != _time(chunk)
    ):
        raise IndexInputError(f"{chunk.chunk_id}: caption belongs to another chunk or time.")
    for record in (*source.tracks, *source.events):
        if _scope(record) != _scope(chunk):
            raise IndexInputError(f"{chunk.chunk_id}: track or event from another recording.")


def _encode(encoder: PassageEncoder, texts: list[str], batch_size: int) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        encoded = encoder.encode_passages(batch)
        if len(encoded) != len(batch):
            raise EmbeddingError(f"Encoder returned {len(encoded)} vectors for {len(batch)}.")
        vectors += [normalize(vector, encoder.dimensions) for vector in encoded]
    return vectors


def _text_reference(
    record: Caption | Summary, identifier: UUID, settings: ModelSettings, collection: str
) -> EmbeddingReference:
    is_caption = isinstance(record, Caption)
    return EmbeddingReference(
        producer_version=PRODUCER,
        video_id=record.video_id,
        camera_id=record.camera_id,
        index_revision_id=record.index_revision_id,
        t_start=record.t_start,
        t_end=record.t_end,
        t_start_abs=record.t_start_abs,
        t_end_abs=record.t_end_abs,
        embedding_id=identifier,
        embedding_type=EmbeddingType.CAPTION if is_caption else EmbeddingType.SUMMARY,
        chunk_id=record.chunk_id if is_caption else None,
        caption_id=record.caption_id if is_caption else None,
        summary_id=None if is_caption else record.summary_id,
        child_chunk_ids=[] if is_caption else list(record.child_chunk_ids),
        collection=collection,
        point_id=identifier,
        model=settings.model_id,
        model_version=settings.model_version,
        embedding_space=settings.embedding_space,
        dimensions=settings.dimensions,
    )


def index_chunks(
    sources: Sequence[ChunkSources], encoder: PassageEncoder, config: ProcessingConfig
) -> IndexBatch:
    text = config.text_embedding_model
    check_encoder(text, encoder)
    for source in sources:
        check_chunk(source, config.visual_embedding_model)
    caption_collection, _ = text_collections(text)
    batch = IndexBatch()
    captioned = [s for s in sources if s.caption is not None]
    vectors = _encode(encoder, [s.caption.text for s in captioned], config.batch_size)
    caption_vectors = {s.chunk.chunk_id: v for s, v in zip(captioned, vectors, strict=True)}

    for source in sources:
        payload = chunk_payload(source)
        visual = source.visual.reference
        batch.add(
            visual.collection,
            IndexPoint(
                visual.point_id,
                payload,
                dense=source.visual.vector,
                provenance={"embedding_type": "visual", "embedding_id": str(visual.embedding_id)},
            ),
        )
        caption = source.caption
        if caption is None:
            continue
        identifier = text_embedding_id(caption.caption_id, text)
        batch.references.append(_text_reference(caption, identifier, text, caption_collection))
        provenance = {"embedding_type": "caption", "caption_id": str(caption.caption_id)}
        batch.add(
            caption_collection,
            IndexPoint(
                identifier,
                payload,
                dense=caption_vectors[source.chunk.chunk_id],
                provenance=provenance | {"embedding_id": str(identifier)},
            ),
        )
        batch.add(
            LEXICAL_COLLECTION,
            IndexPoint(
                lexical_point_id(caption.caption_id),
                payload,
                sparse=document_vector(caption.text),
                provenance=provenance,
            ),
        )
    return batch


def index_summaries(
    summaries: Sequence[Summary],
    chunks: Mapping[str, IndexPayload],
    encoder: PassageEncoder,
    config: ProcessingConfig,
) -> IndexBatch:
    text = config.text_embedding_model
    check_encoder(text, encoder)
    _, summary_collection = text_collections(text)
    batch = IndexBatch()
    vectors = _encode(encoder, [s.text for s in summaries], config.batch_size)
    for summary, vector in zip(summaries, vectors, strict=True):
        payload = summary_payload(summary, chunks)
        identifier = text_embedding_id(summary.summary_id, text)
        batch.references.append(_text_reference(summary, identifier, text, summary_collection))
        provenance = {"embedding_type": "summary", "summary_id": str(summary.summary_id)}
        batch.add(
            summary_collection,
            IndexPoint(
                identifier,
                payload,
                dense=vector,
                provenance=provenance | {"embedding_id": str(identifier)},
            ),
        )
        batch.add(
            LEXICAL_COLLECTION,
            IndexPoint(
                lexical_point_id(summary.summary_id),
                payload,
                sparse=document_vector(summary.text),
                provenance=provenance,
            ),
        )
    return batch


def check_inputs(inputs: IndexInputs, scope: tuple) -> list[ChunkSources]:
    chunks = sorted(inputs.chunks, key=lambda s: s.chunk.chunk_index)
    if not chunks:
        raise IndexInputError("No chunks to index.")
    ids = [s.chunk.chunk_id for s in chunks]
    if len(ids) != len(set(ids)):
        raise IndexInputError("Each chunk must appear once.")
    summaries = [s.summary_id for s in inputs.summaries]
    if len(summaries) != len(set(summaries)):
        raise IndexInputError("Each summary must appear once.")
    for record in (*(s.chunk for s in chunks), *inputs.summaries):
        if _scope(record) != scope:
            raise IndexInputError("Sources belong to another recording or revision.")
    return chunks
