"""P10/P13 stored inputs over committed P06/P09/P11/P12 stages in PostgreSQL.

Reuses the P11 test setup: stored P06/P09 manifests, real checkpoints, a mocked VLM.
Encoders are deterministic fakes and the index is in memory; no model runs here.
"""

import json
from pathlib import Path

import pytest
from test_caption_stage import FIXTURES, model, setup
from test_caption_stage import stage as caption_stage

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.summaries import save_summary
from recallcam_worker.index_sources import StoredIndexSource, visual_source
from recallcam_worker.stages.text_embeddings import TextIndexStage
from recallcam_worker.stages.visual_embeddings import VisualEmbeddingStage
from recallcam_worker.text_indexing import IndexInputError
from recallcam_worker.visual_embedding import VisualInputError


class ImageEncoder:
    model, model_version = "synthetic-visual-encoder", "fixture/1.0"
    embedding_space, dimensions = "fixture-visual-space-v1", 3

    def __init__(self):
        self.images: list[bytes] = []

    def encode_images(self, images):
        self.images += [Path(path).read_bytes() for path in images]
        return [[1.0, float(len(self.images)), 0.0] for _ in images]


class TextEncoder:
    model, model_version = "synthetic-text-encoder", "fixture/1.0"
    embedding_space, dimensions = "fixture-text-space-v1", 3

    def encode_passages(self, texts):
        return [[0.0, 1.0, float(len(text))] for text in texts]


class Index:
    def __init__(self):
        self.points: dict[str, list] = {}

    def ensure_dense(self, collection, **identity):
        self.points.setdefault(collection, [])

    def ensure_lexical(self, collection="lexical_bm25_v1"):
        self.points.setdefault(collection, [])

    def upsert(self, collection, points):
        self.points[collection] += points


def run_stage(store, context, name, run):
    writer = store.started(context, name)
    run(context, writer)
    store.completed(context, name, None)


def summary_for(context) -> Summary:
    text = (FIXTURES / "summaries.json").read_text()
    for old, new in (
        ("11111111-1111-4111-8111-111111111111", context.video_id),
        ("22222222-2222-4222-8222-222222222222", context.camera_id),
        ("33333333-3333-4333-8333-333333333333", context.index_revision_id),
    ):
        text = text.replace(old, str(new))
    return Summary.model_validate(json.loads(text)[0])


def commit_summary(store, objects, context, summary):
    writer = store.started(context, StageName.SUMMARIES)
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}"
    reference = StorageReference(
        bucket=context.source.bucket,
        key=f"{prefix}/summaries/000000.json",
        content_type="application/json",
    )
    objects.data[reference.bucket, reference.key] = summary.model_dump_json().encode()
    writer.save(
        0,
        reference,
        processed=1,
        total=1,
        unit="summaries",
        persist=lambda session: save_summary(session, summary),
    )
    store.completed(context, StageName.SUMMARIES, None)


def test_stored_inputs_flow_from_p06_p09_through_p10_and_p11_to_p13(database, tmp_path):
    claim, store, objects, _ = setup(database)
    context = claim.context
    with pytest.raises(IndexInputError, match="committed visual_embeddings"):
        StoredIndexSource(database, objects)(context)

    encoder = ImageEncoder()

    def visual(context, writer):
        with visual_source(database, objects, tmp_path) as source:
            VisualEmbeddingStage(source, encoder, objects)(context, writer)
            folder = source.folder
        assert not folder.exists()  # scratch frames are removed

    run_stage(store, context, StageName.VISUAL_EMBEDDINGS, visual)
    # Chunk 0 keeps frames 1 and 2, chunk 1 keeps frame 3: each JPEG is read once.
    assert encoder.images == [b"\xff\xd8\xffsynthetic-jpeg"] * 3

    client, settings, _ = model()
    with client:
        run_stage(
            store,
            context,
            StageName.CAPTIONS,
            caption_stage(database, objects, client, settings),
        )
    with pytest.raises(IndexInputError, match="committed summaries"):
        StoredIndexSource(database, objects)(context)
    summary = summary_for(context)
    commit_summary(store, objects, context, summary)

    inputs = StoredIndexSource(database, objects)(context)
    first, second = inputs.chunks
    assert [c.chunk.chunk_index for c in inputs.chunks] == [0, 1]
    assert first.caption.text == "A person carries a red backpack."
    assert second.caption is None  # explicitly skipped static chunk
    assert first.visual.reference.chunk_id == first.chunk.chunk_id
    assert [f.t for f in first.visual.frames] == sorted(f.t for f in first.visual.frames)
    assert len(first.tracks) == 1 and len(first.events) == 1
    assert inputs.summaries == [summary]

    index = Index()
    run_stage(
        store,
        context,
        StageName.TEXT_EMBEDDINGS,
        TextIndexStage(StoredIndexSource(database, objects), TextEncoder(), index, objects),
    )
    assert {name: len(points) for name, points in index.points.items()} == {
        "visual_fixture_visual_space_v1": 2,
        "caption_fixture_text_space_v1": 1,
        "summary_fixture_text_space_v1": 1,
        "lexical_bm25_v1": 2,
    }
    caption_point = index.points["caption_fixture_text_space_v1"][0]
    assert caption_point.payload.objects == ["person"]
    assert caption_point.payload.camera_id == context.camera_id


def test_missing_frame_image_fails(database, tmp_path):
    claim, _, objects, _ = setup(database)
    context = claim.context
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}"
    frames = [key for bucket, key in objects.data if key.startswith(f"{prefix}/frames/")]
    del objects.data[context.source.bucket, frames[0]]
    with visual_source(database, objects, tmp_path) as source, pytest.raises(KeyError):
        source(context)


def test_reordered_visual_manifest_is_rejected(database, tmp_path):
    claim, store, objects, _ = setup(database)
    context = claim.context
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}"

    def visual(context, writer):
        with visual_source(database, objects, tmp_path) as source:
            VisualEmbeddingStage(source, ImageEncoder(), objects)(context, writer)

    run_stage(store, context, StageName.VISUAL_EMBEDDINGS, visual)
    key = f"{prefix}/visual_embeddings/000000.json"
    document = json.loads(objects.data[context.source.bucket, key])
    document["batch_count"] = 2
    objects.data[context.source.bucket, key] = json.dumps(document).encode()
    client, settings, _ = model()
    with client:
        run_stage(
            store, context, StageName.CAPTIONS, caption_stage(database, objects, client, settings)
        )
    commit_summary(store, objects, context, summary_for(context))
    with pytest.raises(IndexInputError, match="incomplete or reordered"):
        StoredIndexSource(database, objects)(context)


def test_visual_source_rejects_another_execution(database, tmp_path):
    claim, _, objects, _ = setup(database)
    other = claim.context.model_copy(update={"config_revision": "another-revision"})
    with visual_source(database, objects, tmp_path) as source:
        with pytest.raises(VisualInputError, match="P06/P09 handoff"):
            source(other)
