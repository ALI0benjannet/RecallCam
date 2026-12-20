"""Immutable P11 caption/skip coverage; the checkpoint caller owns the transaction."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from recallcam_shared.caption_outputs import CaptionOutput
from recallcam_shared.contracts.captions import Caption
from recallcam_shared.database.models import CaptionOutputRecord


def save_caption_output(session: Session, output: CaptionOutput) -> None:
    chunk = output.chunk
    key = (chunk.index_revision_id, chunk.chunk_id)
    document = output.model_dump(mode="json")
    existing = session.get(CaptionOutputRecord, key)
    if existing is not None:
        if existing.record != document:
            raise ValueError("Conflicting caption output for the same revision/chunk.")
        return
    session.add(
        CaptionOutputRecord(
            index_revision_id=chunk.index_revision_id,
            chunk_id=chunk.chunk_id,
            video_id=chunk.video_id,
            camera_id=chunk.camera_id,
            caption_id=output.caption.caption_id if output.caption else None,
            t_start_abs=chunk.t_start_abs,
            t_end_abs=chunk.t_end_abs,
            record=document,
            producer_version=output.producer_version,
        )
    )


def load_caption_outputs(session: Session, index_revision_id: UUID) -> list[CaptionOutput]:
    rows = session.scalars(
        select(CaptionOutputRecord.record)
        .where(CaptionOutputRecord.index_revision_id == index_revision_id)
        .order_by(CaptionOutputRecord.t_start_abs, CaptionOutputRecord.chunk_id)
    )
    return [CaptionOutput.model_validate(row) for row in rows]


def load_captions(session: Session, index_revision_id: UUID) -> list[Caption]:
    """P12/P13 handoff. Read outputs too when static coverage is needed."""
    return [o.caption for o in load_caption_outputs(session, index_revision_id) if o.caption]
