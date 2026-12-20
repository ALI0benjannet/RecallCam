"""P14 revision validation over stored stage outputs, ending in real P15 publication.

Builds a whole revision on PostgreSQL (P06/P09 manifests, P10, mocked-VLM P11, P12
summaries planned like P12 does, P13) with fake encoders and an in-memory index that
stores exactly the JSON P13 sends Qdrant. Each negative case breaks one output.
"""

from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from test_caption_stage import model, setup
from test_caption_stage import stage as caption_stage
from test_index_sources import ImageEncoder, TextEncoder, run_stage

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.captions import load_captions
from recallcam_shared.database.models import IndexingJob, IndexRevision, JobStage, Video
from recallcam_shared.database.publication import stage_revision
from recallcam_shared.database.summaries import save_summary
from recallcam_shared.indexes.qdrant import LEXICAL_COLLECTION
from recallcam_worker.caption_sources import ManifestCaptionSource
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.index_sources import (
    StoredIndexSource,
    StoredRevisionSource,
    visual_source,
)
from recallcam_worker.publication import ValidatedRevisionPublisher
from recallcam_worker.revision_validation import CHECKS, validate_revision
from recallcam_worker.stages.finalize import FinalizeStage
from recallcam_worker.stages.text_embeddings import TextIndexStage
from recallcam_worker.stages.visual_embeddings import VisualEmbeddingStage
from recallcam_worker.summarization import SummaryInputs, plan_windows
from recallcam_worker.text_indexing import IndexInputError


class Index:
    """Stores the JSON P13 sends to Qdrant; reads it back like the Qdrant adapter."""

    def __init__(self):
        self.collections: dict[str, dict[str, dict]] = {}

    def ensure_dense(self, collection, **identity):
        self.collections.setdefault(collection, {})

    def ensure_lexical(self, collection=LEXICAL_COLLECTION):
        self.collections.setdefault(collection, {})

    def upsert(self, collection, points):
        for point in points:
            item = point.as_json()
            self.collections[collection][item["id"]] = item

    def retrieve(self, collection, point_ids):
        stored = self.collections.get(collection, {})
        return {UUID(i): stored[i] for i in map(str, point_ids) if i in stored}

    def count(self, collection, revision_id):
        stored = self.collections.get(collection, {}).values()
        return sum(p["payload"]["index_revision_id"] == str(revision_id) for p in stored)


def planned_summaries(database, objects, context) -> list[Summary]:
    """What P12 writes: one summary per planned window, children before parents."""
    handoff = ManifestCaptionSource(database, objects)(context)
    with database() as session:
        captions = load_captions(session, context.index_revision_id)
        timezone = session.get(Video, context.video_id).recording_timezone
    windows = plan_windows(
        SummaryInputs(
            timezone, handoff.chunks, handoff.selections, captions, handoff.events, handoff.tracks
        )
    )
    summaries = []
    for window in windows:
        summaries.append(
            Summary(
                producer_version="fixture/1.0",
                video_id=context.video_id,
                camera_id=context.camera_id,
                index_revision_id=context.index_revision_id,
                t_start=window.span.t_start,
                t_end=window.span.t_end,
                t_start_abs=window.span.t_start_abs,
                t_end_abs=window.span.t_end_abs,
                level=window.level,
                child_chunk_ids=window.chunk_ids,
                caption_ids=[c.caption_id for c in window.captions],
                event_ids=[e.event_id for e in window.events],
                child_summary_ids=[c.summary_id for c in window.children],
                static_selections=window.static_selections,
                prompt_version="summary.v0.1",
                summary_id=window.summary_id,
                text=f"Summary of {len(window.chunk_ids)} chunks with a person.",
                model="fixture-llm",
                model_version="fixture/1.0",
            )
        )
    return summaries


@dataclass
class Revision:
    claim: object
    store: DurableCheckpoints
    objects: object
    index: Index
    database: object

    @property
    def context(self):
        return self.claim.context

    def records(self):
        return StoredRevisionSource(self.database, self.objects)(self.context)


def build(database, tmp_path) -> tuple[Revision, object]:
    claim, store, objects, _ = setup(database)
    context = claim.context
    with database.begin() as session:
        job = session.get(IndexingJob, context.job_id)
        video = session.get(Video, context.video_id, with_for_update=True)
        stage_revision(session, job, video)
    store = DurableCheckpoints(database, claim, ValidatedRevisionPublisher(claim))

    def visual(context, writer):
        with visual_source(database, objects, tmp_path) as source:
            VisualEmbeddingStage(source, ImageEncoder(), objects)(context, writer)

    run_stage(store, context, StageName.VISUAL_EMBEDDINGS, visual)
    client, settings, _ = model()
    with client:
        run_stage(
            store, context, StageName.CAPTIONS, caption_stage(database, objects, client, settings)
        )
    summaries = planned_summaries(database, objects, context)
    writer = store.started(context, StageName.SUMMARIES)
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}/summaries"
    for index, summary in enumerate(summaries):
        reference = StorageReference(
            bucket=context.source.bucket,
            key=f"{prefix}/{index:06d}.json",
            content_type="application/json",
        )
        objects.data[reference.bucket, reference.key] = summary.model_dump_json().encode()
        writer.save(
            index,
            reference,
            processed=index + 1,
            total=len(summaries),
            unit="summaries",
            persist=lambda session, item=summary: save_summary(session, item),
        )
    store.completed(context, StageName.SUMMARIES, None)
    index = Index()
    run_stage(
        store,
        context,
        StageName.TEXT_EMBEDDINGS,
        TextIndexStage(StoredIndexSource(database, objects), TextEncoder(), index, objects),
    )
    writer = store.started(context, StageName.FINALIZE)
    return Revision(claim, store, objects, index, database), writer


def failing(result) -> set[str]:
    return {name for name in CHECKS if not getattr(result.checks, name)}


def test_complete_revision_validates_and_is_published(database, tmp_path):
    revision, writer = build(database, tmp_path)
    context = revision.context
    result = FinalizeStage(
        StoredRevisionSource(database, revision.objects), revision.index, revision.objects
    )(context, writer)
    assert result.valid, result.errors
    assert failing(result) == set() and result.errors == []
    key = f"videos/{context.video_id}/indexes/{context.index_revision_id}/finalize/000000.json"
    assert (context.source.bucket, key) in revision.objects.data

    revision.store.completed(context, StageName.FINALIZE, result)
    with database() as session:
        stored = session.get(IndexRevision, context.index_revision_id)
        assert stored.state == "published" and stored.validation["valid"]
        assert session.get(IndexingJob, context.job_id).status == "succeeded"


def mutate_index(revision, collection_prefix, change):
    for name, points in revision.index.collections.items():
        if name.startswith(collection_prefix):
            change(points)
            return
    raise AssertionError(collection_prefix)


def check(revision, writer, records=None):
    records = records or revision.records()
    return validate_revision(records, writer.settings, revision.index)


def drop_first(points):
    points.pop(next(iter(points)))


def stale_copy(points):
    item = dict(next(iter(points.values())))
    item["id"] = str(uuid4())
    points[item["id"]] = item


def tamper_sparse(points):
    for item in points.values():
        item["vector"]["bm25"]["values"][0] += 1


def tamper_camera(points):
    item = next(iter(points.values()))
    item["payload"] = dict(item["payload"], objects=["car"])


@pytest.mark.parametrize(
    ("collection", "change", "expected"),
    [
        ("visual_", drop_first, {"visual_embeddings_complete"}),
        ("caption_", stale_copy, {"text_embeddings_complete"}),
        ("summary_", drop_first, {"text_embeddings_complete"}),
        ("lexical_", tamper_sparse, {"lexical_index_complete"}),
        ("caption_", tamper_camera, {"evidence_references_valid"}),
    ],
)
def test_broken_index_fails_only_its_check(database, tmp_path, collection, change, expected):
    revision, writer = build(database, tmp_path)
    mutate_index(revision, collection, change)
    result = check(revision, writer)
    assert not result.valid and failing(result) == expected and result.errors


def test_broken_sources_fail_their_checks(database, tmp_path):
    revision, writer = build(database, tmp_path)
    records = revision.records()

    missing_summary = replace(records, summaries=records.summaries[1:])
    result = check(revision, writer, missing_summary)
    assert "summaries_complete" in failing(result)

    missing_caption = replace(records, caption_outputs=records.caption_outputs[1:])
    assert "caption_coverage_complete" in failing(check(revision, writer, missing_caption))

    late = records.chunks[1].model_copy(update={"t_start": 12.0})
    gap = replace(records, chunks=[records.chunks[0], late])
    assert "chunk_coverage_complete" in failing(check(revision, writer, gap))

    orphan = records.events[0].model_copy(update={"track_id": 999})
    result = check(revision, writer, replace(records, events=[orphan]))
    assert "tracks_and_events_valid" in failing(result)

    assert all(error.split(":")[0] in CHECKS for error in result.errors)


def test_invalid_result_is_not_published(database, tmp_path):
    revision, writer = build(database, tmp_path)
    mutate_index(revision, "visual_", drop_first)
    context = revision.context
    result = FinalizeStage(
        StoredRevisionSource(database, revision.objects), revision.index, revision.objects
    )(context, writer)
    assert not result.valid
    with pytest.raises(ValueError, match="validation or publication failed"):
        revision.store.completed(context, StageName.FINALIZE, result)
    with database() as session:
        assert session.get(IndexRevision, context.index_revision_id).state == "staged"
        assert session.get(JobStage, (context.job_id, StageName.FINALIZE)).status == "running"


def test_validation_needs_the_committed_text_stage(database, tmp_path):
    claim, _, objects, _ = setup(database)
    with pytest.raises(IndexInputError, match="committed visual_embeddings"):
        StoredRevisionSource(database, objects)(claim.context)
