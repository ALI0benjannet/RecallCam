"""Stored P12 summaries. The caller owns the transaction."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.models import SummaryRecord


def save_summary(session: Session, summary: Summary) -> None:
    """Idempotent: a replay with the same summary ID replaces the row."""
    session.merge(
        SummaryRecord(
            summary_id=summary.summary_id,
            video_id=summary.video_id,
            camera_id=summary.camera_id,
            index_revision_id=summary.index_revision_id,
            level=summary.level.value,
            t_start_abs=summary.t_start_abs,
            t_end_abs=summary.t_end_abs,
            record=summary.model_dump(mode="json"),
            schema_version=summary.schema_version,
            producer_version=summary.producer_version,
        )
    )


def load_summaries(session: Session, index_revision_id: UUID) -> list[Summary]:
    rows = session.scalars(
        select(SummaryRecord.record)
        .where(SummaryRecord.index_revision_id == index_revision_id)
        .order_by(SummaryRecord.t_start_abs, SummaryRecord.summary_id)
    )
    return [Summary.model_validate(row) for row in rows]
