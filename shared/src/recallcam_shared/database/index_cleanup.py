"""Durable P15 destination inventory; no external requests in application code."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.database.models import IndexCleanupTask, IndexCollection, IndexRevision
from recallcam_shared.embeddings.vectors import collection_name
from recallcam_shared.indexes.qdrant import LEXICAL_COLLECTION


def index_collections(config: ProcessingConfig) -> tuple[str, ...]:
    return (
        collection_name("visual", config.visual_embedding_model.embedding_space),
        collection_name("caption", config.text_embedding_model.embedding_space),
        collection_name("summary", config.text_embedding_model.embedding_space),
        LEXICAL_COLLECTION,
    )


def schedule_cleanup(session: Session, revision: IndexRevision) -> IndexCleanupTask:
    task = session.get(IndexCleanupTask, revision.index_revision_id)
    if task is None:
        task = IndexCleanupTask(index_revision_id=revision.index_revision_id)
        session.add(task)
        session.flush()
    return task


def register_collections(
    session: Session, revision: IndexRevision, config: ProcessingConfig
) -> None:
    if revision.state != "staged" or revision.config_revision != config.config_revision:
        raise ValueError("Index destinations require the staged configuration revision.")
    task = schedule_cleanup(session, revision)
    if task.completed_at is not None:
        raise ValueError("A cleaned revision cannot receive index writes.")
    existing = set(
        session.scalars(
            select(IndexCollection.collection).where(
                IndexCollection.index_revision_id == revision.index_revision_id
            )
        )
    )
    for collection in index_collections(config):
        if collection not in existing:
            session.add(
                IndexCollection(index_revision_id=revision.index_revision_id, collection=collection)
            )
