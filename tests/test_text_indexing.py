"""P13 checks on the P01 synthetic recording, with fake encoders and a fake index.

The Qdrant tests use the Compose Qdrant service with throwaway collections and are
skipped when it is unreachable. They read through the real R03 retrievers.
"""

import json
import math
import os
from datetime import UTC, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from recallcam_backend.query.retrieval.hybrid import DenseRetriever, LexicalRetriever
from recallcam_backend.query.retrieval.models import PayloadFilter, SearchScope
from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.indexing import IndexPayload
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.contracts.query import Retriever
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.embeddings.vectors import EmbeddingError
from recallcam_shared.indexes.lexical import document_vector, query_vector, tokenize
from recallcam_shared.indexes.qdrant import (
    LEXICAL_COLLECTION,
    IndexPoint,
    QdrantError,
    QdrantIndex,
    QdrantLexicalIndex,
    qdrant_chunk_lookup,
    scope_filter,
)
from recallcam_worker.pipeline import STAGES
from recallcam_worker.stages.text_embeddings import TextIndexStage, load_manifest
from recallcam_worker.text_indexing import (
    ChunkSources,
    IndexInputError,
    IndexInputs,
    chunk_payload,
    index_chunks,
    index_summaries,
    lexical_point_id,
    summary_payload,
    text_embedding_id,
)
from recallcam_worker.visual_embedding import ChunkVisualEmbedding

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
OTHER = UUID("44444444-4444-4444-8444-444444444444")


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def config(**changes) -> ProcessingConfig:
    return ProcessingConfig.model_validate(load("config") | changes)


CHUNKS = [Chunk.model_validate(c) for c in load("chunks")]
CAPTION = Caption.model_validate(load("captions")[0])
TRACKS = [Track.model_validate(t) for t in load("tracks")]
EVENTS = [Event.model_validate(e) for e in load("events")]
SUMMARY = Summary.model_validate(load("summaries")[0])
VISUAL_REFERENCE = EmbeddingReference.model_validate(load("embeddings")[0])


def visual(chunk: Chunk, vector=(1.0, 0.0, 0.0)) -> ChunkVisualEmbedding:
    reference = VISUAL_REFERENCE.model_copy(
        update={
            "chunk_id": chunk.chunk_id,
            "t_start": chunk.t_start,
            "t_end": chunk.t_end,
            "t_start_abs": chunk.t_start_abs,
            "t_end_abs": chunk.t_end_abs,
            "embedding_id": UUID(int=chunk.chunk_index + 1),
            "point_id": UUID(int=chunk.chunk_index + 1),
            "collection": "visual_fixture_visual_space_v1",
        }
    )
    return ChunkVisualEmbedding(reference, list(vector), ())


def sources() -> list[ChunkSources]:
    first, second = CHUNKS
    return [
        ChunkSources(first, visual(first), CAPTION, TRACKS, EVENTS),
        ChunkSources(second, visual(second, (0.0, 1.0, 0.0)), None, TRACKS, EVENTS),
    ]


class FakeEncoder:
    """Maps a passage to a fixed 3-d direction by keyword; records every call."""

    def __init__(self, **changes):
        settings = config().text_embedding_model.model_copy(update=changes)
        self.model = settings.model_id
        self.model_version = settings.model_version
        self.embedding_space = settings.embedding_space
        self.dimensions = settings.dimensions
        self.calls: list[list[str]] = []

    def encode_passages(self, texts):
        self.calls.append(list(texts))
        return [[2.0, 0.0, 0.0] if "person" in t.lower() else [0.0, 0.0, 3.0] for t in texts]


# --- lexical --------------------------------------------------------------------------


def test_tokens_ignore_case_and_accents():
    assert tokenize("Un Vélo rouge, près de l'entrée!") == [
        "un", "velo", "rouge", "pres", "de", "l", "entree",
    ]  # fmt: skip


def test_bm25_weights_saturate_with_repetition_and_shrink_with_length():
    once = document_vector("red bag")
    twice = document_vector("red red bag")
    long = document_vector("red " + "filler " * 80)
    weight = dict(zip(once.indices, once.values, strict=True))
    red = query_vector("red").indices[0]
    assert dict(zip(twice.indices, twice.values, strict=True))[red] > weight[red]
    assert dict(zip(twice.indices, twice.values, strict=True))[red] < 2 * weight[red]
    assert dict(zip(long.indices, long.values, strict=True))[red] < weight[red]
    assert query_vector("Red red RED").values == [1.0]
    assert query_vector("!!").indices == []


# --- payloads and points ----------------------------------------------------------------


def test_chunk_payload_collects_objects_events_zones_and_colours():
    first, second = (chunk_payload(s) for s in sources())
    assert first.objects == ["person"]
    assert first.event_types == ["ENTRY"]
    assert first.zone_ids == [UUID("99999999-9999-4999-8999-999999999993")]
    assert first.colours == ["black"]
    # The track ends at 10 s and the event cites chunk 0 only.
    assert (second.objects, second.event_types, second.colours) == ([], [], [])
    assert first.chunk_id == CHUNKS[0].chunk_id and first.summary_id is None


def test_summary_payload_is_the_union_of_its_child_chunks():
    payloads = {s.chunk.chunk_id: chunk_payload(s) for s in sources()}
    payload = summary_payload(SUMMARY, payloads)
    assert payload.summary_id == SUMMARY.summary_id and payload.chunk_id is None
    assert payload.child_chunk_ids == SUMMARY.child_chunk_ids
    assert (payload.objects, payload.event_types, payload.colours) == (
        ["person"],
        ["ENTRY"],
        ["black"],
    )
    with pytest.raises(IndexInputError, match="unknown chunks"):
        summary_payload(SUMMARY, {CHUNKS[0].chunk_id: payloads[CHUNKS[0].chunk_id]})


def test_chunk_batch_writes_visual_caption_and_lexical_points():
    encoder = FakeEncoder()
    batch = index_chunks(sources(), encoder, config())
    assert encoder.calls == [[CAPTION.text]]
    visual_points = batch.points["visual_fixture_visual_space_v1"]
    assert [p.point_id for p in visual_points] == [UUID(int=1), UUID(int=2)]
    assert visual_points[1].dense == [0.0, 1.0, 0.0]
    (caption_point,) = batch.points["caption_fixture_text_space_v1"]
    (lexical_point,) = batch.points[LEXICAL_COLLECTION]
    assert caption_point.dense == [1.0, 0.0, 0.0]  # normalized
    assert caption_point.point_id == text_embedding_id(
        CAPTION.caption_id, config().text_embedding_model
    )
    assert lexical_point.point_id == lexical_point_id(CAPTION.caption_id)
    assert lexical_point.sparse == document_vector(CAPTION.text)
    assert caption_point.as_json()["payload"]["caption_id"] == str(CAPTION.caption_id)
    assert caption_point.as_json()["payload"]["kind"] == "chunk"
    (reference,) = batch.references
    assert reference.embedding_type == "caption" and reference.caption_id == CAPTION.caption_id
    assert (reference.chunk_id, reference.dimensions) == (CAPTION.chunk_id, 3)
    assert reference.collection == "caption_fixture_text_space_v1"


def test_summary_batch_writes_dense_and_lexical_points():
    payloads = {s.chunk.chunk_id: chunk_payload(s) for s in sources()}
    batch = index_summaries([SUMMARY], payloads, FakeEncoder(), config())
    (dense,) = batch.points["summary_fixture_text_space_v1"]
    (lexical,) = batch.points[LEXICAL_COLLECTION]
    assert dense.as_json()["payload"]["kind"] == "summary"
    assert lexical.point_id == lexical_point_id(SUMMARY.summary_id)
    (reference,) = batch.references
    assert reference.embedding_type == "summary"
    assert reference.child_chunk_ids == SUMMARY.child_chunk_ids


def test_inconsistent_inputs_are_rejected():
    first, second = CHUNKS
    good = sources()[0]
    shifted = CAPTION.model_copy(
        update={"t_end": 9.0, "t_end_abs": CAPTION.t_end_abs - timedelta(seconds=1)}
    )
    other_model = visual(first)
    other_model = ChunkVisualEmbedding(
        other_model.reference.model_copy(update={"model_version": "fixture/2.0"}),
        other_model.vector,
        (),
    )
    provisional = first.model_copy(update={"boundary_status": "provisional"})
    foreign_track = TRACKS[0].model_copy(update={"video_id": OTHER})
    cases = [
        (ChunkSources(provisional, good.visual), "not final"),
        (ChunkSources(first, visual(second)), "another chunk"),
        (ChunkSources(first, other_model), "visual model"),
        (ChunkSources(second, visual(second), CAPTION), "caption belongs"),
        (ChunkSources(first, visual(first), shifted), "caption belongs"),
        (ChunkSources(first, visual(first), CAPTION, [foreign_track]), "another recording"),
    ]  # fmt: skip
    for source, message in cases:
        with pytest.raises(IndexInputError, match=message):
            index_chunks([source], FakeEncoder(), config())
    with pytest.raises(EmbeddingError, match="does not match"):
        index_chunks(sources(), FakeEncoder(model_version="fixture/2.0"), config())


# --- stage ------------------------------------------------------------------------------


class FakeIndex:
    def __init__(self):
        self.collections: dict[str, tuple] = {}
        self.points: dict[str, dict[UUID, IndexPoint]] = {}

    def ensure_dense(self, collection, *, embedding_space, dimensions, model, version):
        self.collections[collection] = (embedding_space, dimensions, model, version)

    def ensure_lexical(self, collection=LEXICAL_COLLECTION):
        self.collections[collection] = ("bm25",)

    def upsert(self, collection, points):
        assert collection in self.collections
        self.points.setdefault(collection, {}).update({p.point_id: p for p in points})


class FakeStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload(self, path, bucket, key, content_type):
        self.objects[key] = path.read_bytes()


class FakeWriter:
    def __init__(self, settings, checkpoint=None):
        self.checkpoint = checkpoint
        self._settings = settings
        self.saved: list[tuple] = []

    @property
    def settings(self):
        return self._settings

    @property
    def camera(self):
        raise AssertionError("P13 does not read the camera configuration")

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        assert persist is None
        self.saved.append((batch_index, manifest.key, processed, total, unit))


def job_context(video=VIDEO) -> JobContext:
    return JobContext(
        producer_version="fixture/1.0",
        video_id=video,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        job_id=UUID("55555555-5555-4555-8555-555555555555"),
        source=StorageReference(bucket="recallcam", key=f"videos/{video}/a/original.mp4"),
        config_revision="fixture-pipeline-v1",
        camera_config_revision=UUID("66666666-6666-4666-8666-666666666666"),
    )


def inputs() -> IndexInputs:
    return IndexInputs(list(reversed(sources())), [SUMMARY])


def test_stage_indexes_chunks_then_summaries_and_resumes(tmp_path):
    index, storage = FakeIndex(), FakeStorage()
    stage = TextIndexStage(lambda c: inputs(), FakeEncoder(), index, storage, chunks_per_batch=1)
    writer = FakeWriter(config())
    stage(job_context(), writer)

    prefix = f"videos/{VIDEO}/indexes/{REVISION}/text_embeddings"
    assert writer.saved == [
        (0, f"{prefix}/000000.json", 1, 3, "records"),
        (1, f"{prefix}/000001.json", 2, 3, "records"),
        (2, f"{prefix}/000002.json", 3, 3, "records"),
    ]
    assert sorted(index.collections) == [
        "caption_fixture_text_space_v1",
        LEXICAL_COLLECTION,
        "summary_fixture_text_space_v1",
        "visual_fixture_visual_space_v1",
    ]
    assert {name: len(points) for name, points in index.points.items()} == {
        "visual_fixture_visual_space_v1": 2,
        "caption_fixture_text_space_v1": 1,
        "summary_fixture_text_space_v1": 1,
        LEXICAL_COLLECTION: 2,
    }
    path = tmp_path / "m.json"
    path.write_bytes(storage.objects[writer.saved[2][1]])
    manifest = load_manifest(path)
    assert manifest["points"]["summary_fixture_text_space_v1"] == [
        str(text_embedding_id(SUMMARY.summary_id, config().text_embedding_model))
    ]
    assert [r["embedding_type"] for r in manifest["references"]] == ["summary"]

    checkpoint = Checkpoint(
        producer_version="p03/1.0",
        job_id=job_context().job_id,
        index_revision_id=REVISION,
        config_revision="fixture-pipeline-v1",
        stage=StageName.TEXT_EMBEDDINGS,
        batch_index=1,
        output_manifest=StorageReference(bucket="recallcam", key=writer.saved[1][1]),
        claim_token=UUID("77777777-7777-4777-8777-777777777777"),
    )
    before = dict(storage.objects)
    encoder = FakeEncoder()
    resumed = FakeWriter(config(), checkpoint)
    TextIndexStage(lambda c: inputs(), encoder, index, storage, chunks_per_batch=1)(
        job_context(), resumed
    )
    assert resumed.saved == [writer.saved[2]]
    assert encoder.calls == [[SUMMARY.text]]
    assert storage.objects == before


def test_stage_rejects_foreign_duplicate_or_empty_sources():
    cases = [
        (inputs(), OTHER, "another recording"),
        (IndexInputs(sources() + sources()[:1]), VIDEO, "once"),
        (IndexInputs(sources(), [SUMMARY, SUMMARY]), VIDEO, "once"),
        (IndexInputs([]), VIDEO, "No chunks"),
    ]
    for item, video, message in cases:
        stage = TextIndexStage(lambda c, item=item: item, FakeEncoder(), FakeIndex(), FakeStorage())
        with pytest.raises(IndexInputError, match=message):
            stage(job_context(video), FakeWriter(config()))


def test_stage_is_not_registered_until_the_pipeline_is_complete():
    stage = next(s for s in STAGES if s.name == StageName.TEXT_EMBEDDINGS)
    assert stage.run is None


# --- Qdrant -------------------------------------------------------------------------------


def scope(**changes) -> SearchScope:
    values = {"camera_ids": frozenset({CAMERA}), "revision_ids": frozenset({REVISION})}
    return SearchScope(**(values | changes))


def test_scope_filter_applies_camera_revision_time_and_kind():
    window = scope(t_start_abs=CHUNKS[0].t_start_abs, t_end_abs=CHUNKS[1].t_start_abs)
    body = scope_filter(PayloadFilter(window, "summary"))
    keys = [(c["key"], next(iter(c.get("match", c.get("range"))))) for c in body["must"]]
    assert keys == [
        ("camera_id", "any"),
        ("index_revision_id", "any"),
        ("kind", "value"),
        ("t_start_abs", "lt"),
        ("t_end_abs", "gt"),
    ]
    assert scope_filter(PayloadFilter(scope(camera_ids=frozenset()))) is None
    assert scope_filter(PayloadFilter(scope(revision_ids=frozenset()))) is None


def _qdrant() -> QdrantIndex | None:
    url = os.environ.get("QDRANT_URL")
    if not url:
        return None
    client = httpx.Client(base_url=url, timeout=10)
    try:
        client.get("/readyz").raise_for_status()
    except httpx.HTTPError:
        return None
    return QdrantIndex(client)


@pytest.fixture
def qdrant():
    index = _qdrant()
    if index is None:
        pytest.skip("Qdrant is unreachable")
    names: list[str] = []
    yield index, names
    for name in names:
        index._client.delete(f"/collections/{name}")


class Encoder:
    embedding_space = "fixture-text-space-v1"

    def encode(self, texts):
        return FakeEncoder().encode_passages(texts)


def test_qdrant_round_trip_through_the_r03_retrievers(qdrant):
    index, names = qdrant
    suffix = uuid4().hex[:8]
    caption, summary, lexical = (f"test_p13_{kind}_{suffix}" for kind in ("cap", "sum", "lex"))
    names += [caption, summary, lexical]
    model = config().text_embedding_model
    for name in (caption, summary):
        index.ensure_dense(
            name, embedding_space=model.embedding_space, dimensions=3,
            model=model.model_id, version=model.model_version,
        )  # fmt: skip
        index.ensure_dense(  # idempotent
            name, embedding_space=model.embedding_space, dimensions=3,
            model=model.model_id, version=model.model_version,
        )  # fmt: skip
    index.ensure_lexical(lexical)
    with pytest.raises(QdrantError, match="holds"):
        index.ensure_dense(caption, embedding_space="other", dimensions=3, model="m", version="v")

    payloads = {s.chunk.chunk_id: chunk_payload(s) for s in sources()}
    batch = index_chunks(sources(), FakeEncoder(), config())
    index.upsert(caption, batch.points["caption_fixture_text_space_v1"])
    index.upsert(lexical, batch.points[LEXICAL_COLLECTION])
    # A second recording on another camera, and a static chunk with a French caption.
    other_camera = payloads[CHUNKS[1].chunk_id].model_copy(update={"camera_id": OTHER})
    french = IndexPoint(
        uuid4(), payloads[CHUNKS[1].chunk_id], sparse=document_vector("Un vélo près de l'entrée")
    )
    foreign = IndexPoint(uuid4(), other_camera, sparse=document_vector("person entering"))
    index.upsert(lexical, [french, foreign])
    summaries = index_summaries([SUMMARY], payloads, FakeEncoder(), config())
    index.upsert(summary, summaries.points["summary_fixture_text_space_v1"])
    index.upsert(lexical, summaries.points[LEXICAL_COLLECTION])
    index.upsert(caption, batch.points["caption_fixture_text_space_v1"])  # replay: no duplicate
    assert index.count(caption, REVISION) == 1
    assert index.embedding_space(caption) == model.embedding_space

    dense = DenseRetriever(Retriever.DENSE_CAPTION, Encoder(), index, caption)
    (hit,) = dense.search("a person", scope(), 5)
    assert hit.chunk_ids == [CHUNKS[0].chunk_id] and math.isclose(hit.score, 1, rel_tol=1e-5)
    assert hit.t_start_abs == CHUNKS[0].t_start_abs
    assert dense.search("a person", scope(camera_ids=frozenset({OTHER})), 5) == []
    late = scope(t_start_abs=CHUNKS[1].t_start_abs)  # chunk 0 ends exactly there
    assert dense.search("a person", late, 5) == []
    utc = scope(t_start_abs=CHUNKS[0].t_start_abs.astimezone(UTC), t_end_abs=CHUNKS[1].t_end_abs)
    assert len(dense.search("a person", utc, 5)) == 1

    bm25 = LexicalRetriever(QdrantLexicalIndex(index, lexical))
    hits = bm25.search("velo entree", scope(), 5)
    assert [h.chunk_ids for h in hits] == [[CHUNKS[1].chunk_id]]
    words = CAPTION.text.split()[:3]
    found = bm25.search(" ".join(words), scope(), 5)
    assert found[0].chunk_ids == [CHUNKS[0].chunk_id]
    assert all(h.camera_id == CAMERA for h in found)
    summary_hits = LexicalRetriever(QdrantLexicalIndex(index, lexical), kind="summary").search(
        SUMMARY.text, scope(), 5
    )
    assert [h.summary_id for h in summary_hits] == [SUMMARY.summary_id]
    assert bm25.search("", scope(), 5) == []

    stored = index.retrieve(caption, [batch.points["caption_fixture_text_space_v1"][0].point_id])
    (item,) = stored.values()
    assert item["payload"]["caption_id"] == str(CAPTION.caption_id)
    assert (
        IndexPayload.model_validate(
            {k: v for k, v in item["payload"].items() if k in IndexPayload.model_fields}
        )
        == payloads[CHUNKS[0].chunk_id]
    )

    absent = f"test_p13_absent_{suffix}"
    assert index.retrieve(absent, [uuid4()]) == {} and index.count(absent, REVISION) == 0
    assert index.retrieve(caption, []) == {}
    index.delete(lexical, video_id=VIDEO, revision_id=REVISION)
    assert index.count(lexical, REVISION) == 0
    assert index.count(caption, REVISION) == 1  # other collections are untouched


def test_chunk_lookup_reads_p13_chunk_points_in_collection_order(qdrant):
    index, names = qdrant
    suffix = uuid4().hex[:8]
    visual, caption = f"test_p13_vis_{suffix}", f"test_p13_cap_{suffix}"
    names += [visual, caption]
    model = config().text_embedding_model
    for name in (visual, caption):
        index.ensure_dense(
            name, embedding_space=model.embedding_space, dimensions=3,
            model=model.model_id, version=model.model_version,
        )  # fmt: skip
    payloads = {s.chunk.chunk_id: chunk_payload(s) for s in sources()}
    batch = index_chunks(sources(), FakeEncoder(), config())
    index.upsert(caption, batch.points["caption_fixture_text_space_v1"])  # chunk 0 only
    # The visual collection holds both chunks, and a summary point that cites chunk 1.
    index.upsert(visual, batch.points["visual_fixture_visual_space_v1"])
    summaries = index_summaries([SUMMARY], payloads, FakeEncoder(), config())
    (summary_point,) = summaries.points["summary_fixture_text_space_v1"]
    index.upsert(visual, [summary_point])

    first, second = CHUNKS[0].chunk_id, CHUNKS[1].chunk_id
    lookup = qdrant_chunk_lookup(index, [caption, visual])
    assert lookup(VIDEO, REVISION, first) == payloads[first]
    assert lookup(VIDEO, REVISION, second) == payloads[second]  # falls back to visual
    assert lookup(VIDEO, uuid4(), first) is None  # another revision
    assert lookup(uuid4(), REVISION, first) is None  # another recording
    assert lookup(VIDEO, REVISION, f"{VIDEO}-999999") is None
    absent = f"test_p13_absent_{suffix}"
    assert qdrant_chunk_lookup(index, [absent])(VIDEO, REVISION, first) is None
    assert index.chunk_payload(absent, VIDEO, REVISION, first) is None


def test_chunk_lookup_needs_a_collection():
    with pytest.raises(ValueError, match="at least one collection"):
        qdrant_chunk_lookup(QdrantIndex(httpx.Client(base_url="http://127.0.0.1:9")), [])


def test_unreachable_qdrant_fails_with_a_safe_message():
    index = QdrantIndex(httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5))
    with pytest.raises(QdrantError, match="unreachable"):
        index.embedding_space("anything")


@pytest.mark.skipif(os.environ.get("RECALLCAM_E5_TEST") != "1", reason="set RECALLCAM_E5_TEST=1")
def test_real_e5_matches_french_and_english_queries_to_captions():
    from recallcam_shared.contracts.processing_config import ModelSettings
    from recallcam_shared.embeddings.e5 import E5Encoder

    settings = ModelSettings(
        model_id="intfloat/multilingual-e5-base",
        model_version=os.environ.get("RECALLCAM_E5_REVISION", "main"),
        embedding_space="multilingual-e5-base",
        dimensions=768,
    )
    encoder = E5Encoder(settings, device="cpu")
    captions = encoder.encode_passages(
        [
            "A person in a red jacket rides a bicycle past the entrance.",
            "A white van is parked in the loading area; nobody is visible.",
        ]
    )
    queries = encoder.encode(
        ["quelqu'un à vélo près de l'entrée", "camionnette garée", "cyclist near the door"]
    )
    assert all(len(v) == 768 for v in captions + queries)

    def score(a, b):
        return math.fsum(x * y for x, y in zip(a, b, strict=True))

    bike, van = captions
    for query, expected, other in ((queries[0], bike, van), (queries[1], van, bike)):
        assert score(query, expected) > score(query, other)
    assert score(queries[2], bike) > score(queries[2], van)
