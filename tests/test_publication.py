"""P15 metadata tests. All validation results and stage outputs are explicitly synthetic."""

from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from test_indexing_worker import Queue, enqueue, expire, fixture, save

from recallcam_backend.query.authorization import Catalogue
from recallcam_backend.query.catalogue import PostgresCatalogue, load_catalogue
from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import QueueMessage, StageName
from recallcam_shared.database.models import (
    AuditEvent,
    Camera,
    IndexingJob,
    IndexRevision,
    JobAttempt,
    JobStage,
    OutboxEvent,
    PublishedIndex,
    Video,
)
from recallcam_shared.database.publication import stage_revision
from recallcam_shared.recording_deletion import mark_for_deletion, purge_marked_recording
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import LostClaim, claim_next
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.indexing_service import PUBLISH_REVISION
from recallcam_worker.pipeline import STAGES
from recallcam_worker.publication import ValidatedRevisionPublisher


def make_claim(factory, client, *, video_id=None):
    if video_id is None:
        job_id = enqueue(factory, client)
    else:
        with factory.begin() as session:
            prior = session.scalar(
                select(IndexingJob)
                .where(IndexingJob.video_id == video_id)
                .order_by(IndexingJob.enqueue_order.desc())
                .limit(1)
            )
            job = IndexingJob(
                video_id=video_id,
                config_revision=prior.config_revision,
                config_snapshot=prior.config_snapshot,
                source_sha256=prior.source_sha256,
            )
            session.add(job)
            session.flush()
            job_id = job.job_id
            for n, stage in enumerate(StageName):
                session.add(JobStage(job_id=job_id, stage=stage, position=n))
            session.add(
                OutboxEvent(
                    job_id=job_id,
                    payload=QueueMessage(producer_version="fixture/1", job_id=job_id).model_dump(
                        mode="json"
                    ),
                )
            )
        reconcile_indexing(factory, client)
    with factory.begin() as session:
        job = session.get(IndexingJob, job_id)
        video = session.get(Video, job.video_id, with_for_update=True)
        stage_revision(session, job, video)
    return claim_next(factory, client, "test-worker", enabled=True)


def finishing(factory, claim, publish=None):
    store = DurableCheckpoints(factory, claim, publish or ValidatedRevisionPublisher(claim))
    for stage in list(StageName)[:-1]:
        save(store.started(claim.context, stage))
        store.completed(claim.context, stage, None)
    save(store.started(claim.context, StageName.FINALIZE))
    return store


def validation(claim, valid=True):
    data = fixture("validation")
    data.update(
        video_id=claim.context.video_id,
        index_revision_id=claim.context.index_revision_id,
        valid=valid,
    )
    data["checks"]["lexical_index_complete"] = valid
    data["errors"] = [] if valid else ["Synthetic missing lexical entry."]
    return IndexValidationResult.model_validate(data)


def published(factory, client):
    claim = make_claim(factory, client)
    finishing(factory, claim).completed(claim.context, StageName.FINALIZE, validation(claim))
    return claim


def test_staging_or_succeeded_job_alone_never_makes_a_recording_searchable(database):
    client = Queue()
    claim = make_claim(database, client)
    with database.begin() as session:
        assert (
            stage_revision(
                session,
                session.get(IndexingJob, claim.context.job_id),
                session.get(Video, claim.context.video_id),
            ).state
            == "staged"
        )
        assert not load_catalogue(session).searchable()
        session.get(IndexingJob, claim.context.job_id).status = "succeeded"
    assert (
        PostgresCatalogue(database)().recordings[claim.context.video_id].published_revision_id
        is None
    )
    assert PUBLISH_REVISION is None and all(stage.run is None for stage in STAGES)


def test_publication_activates_revision_and_completes_job_in_one_transaction(database):
    claim = published(database, Queue())
    catalogue = PostgresCatalogue(database)()
    assert isinstance(catalogue, Catalogue)
    assert (
        catalogue.recordings[claim.context.video_id].published_revision_id
        == claim.context.index_revision_id
    )
    with database() as session:
        rev = session.get(IndexRevision, claim.context.index_revision_id)
        assert rev.state == "published" and rev.validation["valid"]
        assert rev.published_at is not None
        assert session.get(IndexingJob, claim.context.job_id).status == "succeeded"
        assert session.scalar(select(JobAttempt)).status == "succeeded"
        assert session.query(AuditEvent).filter_by(action="video.index_published").count() == 1
    with pytest.raises(LostClaim):
        finishing(database, claim)


@pytest.mark.parametrize(
    "failure",
    [
        "validation",
        "forged_receipt",
        "revision",
        "source",
        "timeline",
        "config",
        "stale_lease",
        "incomplete",
    ],
)
def test_rejected_replacement_preserves_old_publication(database, failure):
    client = Queue()
    old = published(database, client)
    new = make_claim(database, client, video_id=old.context.video_id)
    store = finishing(database, new)
    result = validation(new)
    if failure == "validation":
        result = validation(new, False)
    elif failure == "forged_receipt":
        result = validation(new, False).model_copy(update={"valid": True, "errors": []})
    elif failure == "revision":
        result = result.model_copy(update={"index_revision_id": uuid4()})
    elif failure == "stale_lease":
        expire(database)
    elif failure == "source":
        with database.begin() as session:
            session.get(IndexRevision, new.context.index_revision_id).source_key = "mismatched"
    elif failure == "timeline":
        with database.begin() as session:
            session.get(IndexRevision, new.context.index_revision_id).recording_start = (
                datetime.now(UTC) + timedelta(days=1)
            )
    elif failure == "config":
        with database.begin() as session:
            session.get(IndexRevision, new.context.index_revision_id).config_revision = (
                "another-version"
            )
    else:
        with database.begin() as session:
            session.get(JobStage, (new.context.job_id, StageName.PERCEPTION)).status = "pending"
    with pytest.raises((ValueError, LostClaim)):
        store.completed(new.context, StageName.FINALIZE, result)
    assert (
        PostgresCatalogue(database)().recordings[old.context.video_id].published_revision_id
        == old.context.index_revision_id
    )
    with database() as session:
        assert session.get(IndexRevision, new.context.index_revision_id).state == "staged"
        assert session.query(AuditEvent).filter_by(action="video.index_published").count() == 1


def test_rollback_after_pointer_switch_keeps_old_revision_then_retry_succeeds(database):
    client = Queue()
    old = published(database, client)
    new = make_claim(database, client, video_id=old.context.video_id)
    publisher = ValidatedRevisionPublisher(new)

    def fail_after_switch(session, context, result):
        publisher(session, context, result)
        session.flush()
        raise RuntimeError("fixture interruption")

    store = finishing(database, new, fail_after_switch)
    with pytest.raises(RuntimeError):
        store.completed(new.context, StageName.FINALIZE, validation(new))
    assert (
        PostgresCatalogue(database)().recordings[old.context.video_id].published_revision_id
        == old.context.index_revision_id
    )
    store.publish = publisher
    store.completed(new.context, StageName.FINALIZE, validation(new))
    with database() as session:
        assert session.get(IndexRevision, old.context.index_revision_id).state == "superseded"
        assert session.query(AuditEvent).filter_by(action="video.index_published").count() == 2
    assert (
        PostgresCatalogue(database)().recordings[old.context.video_id].published_revision_id
        == new.context.index_revision_id
    )


def test_failed_job_during_reprocessing_does_not_hide_previous_revision(database):
    client = Queue()
    old = published(database, client)
    new = make_claim(database, client, video_id=old.context.video_id)
    store = DurableCheckpoints(database, new, ValidatedRevisionPublisher(new))
    store.started(new.context, StageName.PREPARE)
    store.failed(new.context, StageName.PREPARE, RuntimeError("fixture"))
    assert (
        PostgresCatalogue(database)().recordings[old.context.video_id].published_revision_id
        == old.context.index_revision_id
    )


def test_deletion_revokes_before_storage_and_purge_cascades(database):
    client = Queue()
    old = published(database, client)
    new = make_claim(database, client, video_id=old.context.video_id)
    store = finishing(database, new)
    with database.begin() as session:
        video = session.get(Video, old.context.video_id, with_for_update=True)
        mark_for_deletion(session, video, actor_id=None)
    assert not PostgresCatalogue(database)().searchable()
    with database() as session:
        assert session.get(IndexRevision, old.context.index_revision_id).state == "revoked"
        assert session.get(PublishedIndex, old.context.video_id) is None
    with pytest.raises(LostClaim):
        store.completed(new.context, StageName.FINALIZE, validation(new))

    class FailingStorage:
        def delete_prefix(self, *args):
            raise RuntimeError("fixture storage outage")

    with pytest.raises(RuntimeError), database.begin() as session:
        purge_marked_recording(session, FailingStorage(), old.context.video_id, actor_id=None)
    assert not PostgresCatalogue(database)().searchable()

    class Storage:
        def delete_prefix(self, *args):
            pass

    with database.begin() as session:
        assert purge_marked_recording(session, Storage(), old.context.video_id, actor_id=None)
    with database() as session:
        assert session.get(IndexRevision, old.context.index_revision_id) is None
        assert session.get(IndexRevision, new.context.index_revision_id) is None
    assert old.context.video_id not in PostgresCatalogue(database)().recordings


def test_pointer_cannot_reference_another_recordings_revision(database):
    client = Queue()
    first = published(database, client)
    second = make_claim(database, client)
    with pytest.raises(IntegrityError), database.begin() as session:
        session.get(PublishedIndex, first.context.video_id).index_revision_id = (
            second.context.index_revision_id
        )
        session.flush()


def test_fresh_catalogue_hides_changed_recordings_and_keeps_archived_cameras(database):
    claim = published(database, Queue())
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id)
        session.get(Camera, video.camera_id).is_active = False
    assert PostgresCatalogue(database)().searchable()
    with database() as stale_session:
        cached = stale_session.get(Video, claim.context.video_id)
        with database.begin() as session:
            session.get(Video, claim.context.video_id).sha256 = "b" * 64
        assert cached.sha256 == "a" * 64
        assert not load_catalogue(stale_session).searchable()


def test_catalogue_sees_old_revision_until_replacement_commits(database):
    # Use committed rows on separate connections so this is an actual concurrent visibility check.
    factory = sessionmaker(database.kw["bind"].engine, expire_on_commit=False)
    release, switched = Event(), Event()
    errors = []
    thread = None
    old = None
    try:
        client = Queue()
        old = published(factory, client)
        new = make_claim(factory, client, video_id=old.context.video_id)
        publisher = ValidatedRevisionPublisher(new)

        def hold(session, context, result):
            publisher(session, context, result)
            session.flush()
            switched.set()
            if not release.wait(5):
                raise TimeoutError("fixture observer timed out")
            return True

        store = finishing(factory, new, hold)

        def finish():
            try:
                store.completed(new.context, StageName.FINALIZE, validation(new))
            except Exception as error:
                errors.append(error)

        thread = Thread(target=finish)
        thread.start()
        assert switched.wait(5)
        assert (
            PostgresCatalogue(factory)().recordings[old.context.video_id].published_revision_id
            == old.context.index_revision_id
        )
        release.set()
        thread.join(5)
        assert not thread.is_alive() and not errors
        assert (
            PostgresCatalogue(factory)().recordings[old.context.video_id].published_revision_id
            == new.context.index_revision_id
        )
    finally:
        release.set()
        if thread:
            thread.join(6)
        if old:
            with factory.begin() as session:
                video = session.get(Video, old.context.video_id)
                if video:
                    camera = video.camera_id
                    session.execute(delete(Video).where(Video.video_id == video.video_id))
                    session.execute(delete(Camera).where(Camera.camera_id == camera))
                session.execute(
                    delete(AuditEvent).where(AuditEvent.resource_id == str(old.context.video_id))
                )


def test_migration_backfills_only_staged_metadata_for_legacy_jobs(database):
    import runpy
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from test_indexing_outbox import make_job

    from recallcam_shared.database.models import Base

    migration = runpy.run_path(
        str(Path(__file__).parents[1] / "migrations/versions/0008_publication_catalogue.py")
    )
    cleanup = runpy.run_path(
        str(Path(__file__).parents[1] / "migrations/versions/0014_index_cleanup.py")
    )
    watches = runpy.run_path(
        str(Path(__file__).parents[1] / "migrations/versions/0015_standing_queries.py")
    )
    connection = database.kw["bind"]
    context = MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
    # DDL stays inside the fixture's outer rollback, restoring the original schema after the test.
    with Operations.context(context):
        watches["downgrade"]()
        cleanup["downgrade"]()
        migration["downgrade"]()
        job_id, video_id = make_job(database)
        with database.begin() as session:
            job = session.get(IndexingJob, job_id)
            job.status = "succeeded"
            revision_id = job.index_revision_id
        migration["upgrade"]()
        cleanup["upgrade"]()
        watches["upgrade"]()
    with database() as session:
        assert session.get(IndexRevision, revision_id).state == "staged"
        assert session.get(PublishedIndex, video_id) is None
        assert not load_catalogue(session).searchable()


def test_database_rejects_false_validation_even_if_state_was_set_manually(database):
    claim = make_claim(database, Queue())
    with pytest.raises(IntegrityError), database.begin() as session:
        rev = session.get(IndexRevision, claim.context.index_revision_id)
        rev.state = "published"
        rev.published_at = datetime.now(UTC)
        rev.validation = validation(claim, False).model_dump(mode="json")
        session.flush()


def test_r04_consumes_real_catalogue_and_drops_superseded_evidence(database):
    from test_retrieval_authorization import OPERATOR, hit, plan

    from recallcam_backend.query.authorization import (
        AccessDenied,
        DropReason,
        build_scope,
        filter_visible,
    )

    client = Queue()
    claim = make_claim(database, client)
    catalogue = PostgresCatalogue(database)
    with pytest.raises(AccessDenied):
        build_scope(OPERATOR, plan(camera_ids=[claim.context.camera_id]), catalogue())
    finishing(database, claim).completed(claim.context, StageName.FINALIZE, validation(claim))
    scope = build_scope(OPERATOR, plan(camera_ids=[claim.context.camera_id]), catalogue())
    evidence = hit(
        video=claim.context.video_id,
        camera=claim.context.camera_id,
        revision=claim.context.index_revision_id,
    )
    assert filter_visible([evidence], scope, catalogue()).kept == [evidence]
    replacement = make_claim(database, client, video_id=claim.context.video_id)
    finishing(database, replacement).completed(
        replacement.context, StageName.FINALIZE, validation(replacement)
    )
    checked = filter_visible([evidence], scope, catalogue())
    assert not checked.kept and checked.dropped == [(evidence, DropReason.STALE_REVISION)]
