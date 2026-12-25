"""P14 recovery and negative cases: resumed finalize, foreign records, malformed state.

Reuses the whole-revision fixture of test_revision_validation (PostgreSQL, fake encoders,
an index that stores exactly what P13 sends Qdrant).
"""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from test_revision_validation import build, check, drop_first, failing, mutate_index, stale_copy

from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.database.models import IndexRevision, JobStage
from recallcam_worker.index_sources import StoredRevisionSource
from recallcam_worker.revision_validation import CHECKS, MAX_ERRORS, Report
from recallcam_worker.stages.finalize import FinalizeStage


def finalize(revision, records=None):
    source = records or StoredRevisionSource(revision.database, revision.objects)
    return FinalizeStage(source, revision.index, revision.objects)


def manifest_of(revision):
    context = revision.context
    key = f"videos/{context.video_id}/indexes/{context.index_revision_id}/finalize/000000.json"
    return json.loads(revision.objects.data[context.source.bucket, key])


def resume(revision):
    """What a reclaim does: the running stage goes back to pending, then starts again."""
    context = revision.context
    with revision.database.begin() as session:
        session.get_one(JobStage, (context.job_id, StageName.FINALIZE)).status = "pending"
    return revision.store.started(context, StageName.FINALIZE)


def test_a_resumed_finalize_validates_again_instead_of_reusing_its_verdict(database, tmp_path):
    revision, writer = build(database, tmp_path)
    assert finalize(revision)(revision.context, writer).valid
    assert manifest_of(revision)["valid"]

    mutate_index(revision, "visual_", drop_first)  # the index changed before the restart
    resumed = resume(revision)
    assert resumed.checkpoint is not None  # the earlier valid run left its checkpoint

    result = finalize(revision)(revision.context, resumed)
    assert not result.valid and failing(result) == {"visual_embeddings_complete"}
    assert not manifest_of(revision)["valid"]  # the stored verdict is the new one
    with pytest.raises(ValueError, match="validation or publication failed"):
        revision.store.completed(revision.context, StageName.FINALIZE, result)
    with database() as session:
        assert session.get(IndexRevision, revision.context.index_revision_id).state == "staged"


def test_a_resumed_finalize_on_unchanged_state_still_publishes(database, tmp_path):
    revision, writer = build(database, tmp_path)
    finalize(revision)(revision.context, writer)
    resumed = resume(revision)

    result = finalize(revision)(revision.context, resumed)
    assert result.valid
    revision.store.completed(revision.context, StageName.FINALIZE, result)
    with database() as session:
        assert session.get(IndexRevision, revision.context.index_revision_id).state == "published"


def test_records_of_another_revision_are_refused_before_any_check(database, tmp_path):
    revision, writer = build(database, tmp_path)
    records = revision.records()
    foreign = replace(
        records, source=records.source.model_copy(update={"index_revision_id": uuid4()})
    )
    with pytest.raises(ValueError, match="another recording or revision"):
        finalize(revision, lambda context: foreign)(revision.context, writer)
    assert writer.checkpoint is None  # nothing was stored for the foreign records


def test_a_stale_visual_point_of_the_revision_fails_visual_coverage(database, tmp_path):
    revision, writer = build(database, tmp_path)
    mutate_index(revision, "visual_", stale_copy)
    result = check(revision, writer)
    assert failing(result) == {"visual_embeddings_complete"}
    assert any("holds" in error for error in result.errors)


def test_a_visual_vector_of_the_wrong_size_fails(database, tmp_path):
    revision, writer = build(database, tmp_path)
    records = revision.records()
    first = records.visual[0]
    short = replace(first, vector=first.vector[:-1])
    result = check(revision, writer, replace(records, visual=[short, *records.visual[1:]]))
    assert "visual_embeddings_complete" in failing(result)


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda point: point.update(vector=None),
        lambda point: point.update(vector={"dense": "not a vector"}),
        lambda point: point.pop("vector"),
    ],
    ids=["null-vector", "text-vector", "no-vector"],
)
def test_a_malformed_stored_point_fails_its_check_without_crashing(database, tmp_path, corrupt):
    revision, writer = build(database, tmp_path)
    mutate_index(revision, "visual_", lambda points: corrupt(next(iter(points.values()))))
    result = check(revision, writer)
    assert not result.valid
    assert "visual_embeddings_complete" in failing(result)
    assert all(error.split(":")[0] in CHECKS for error in result.errors)


def test_reasons_are_capped_but_every_failed_check_is_kept():
    report = Report()
    for n in range(MAX_ERRORS + 25):
        report.fail(CHECKS[n % 2], f"reason {n}")
    result = report.result(uuid4(), uuid4())
    assert len(result.errors) == MAX_ERRORS
    assert not result.valid
    assert failing(result) == set(CHECKS[:2])
