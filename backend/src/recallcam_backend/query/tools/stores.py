"""PostgreSQL side of the tool ports."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from recallcam_backend.query.retrieval import SearchScope
from recallcam_backend.query.tools.ports import CaptionedChunk
from recallcam_shared.caption_outputs import CaptionOutput
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.models import CaptionOutputRecord, SummaryRecord


class PostgresCaptions:
    """Immutable P11 outputs, scoped to the exact published revision by R09."""

    def __init__(self, factory: sessionmaker) -> None:
        self.factory = factory

    def captions(self, revision_id: UUID, chunk_ids) -> dict[str, str]:
        if not chunk_ids:
            return {}
        with self.factory() as session:
            rows = session.scalars(
                select(CaptionOutputRecord.record).where(
                    CaptionOutputRecord.index_revision_id == revision_id,
                    CaptionOutputRecord.chunk_id.in_(chunk_ids),
                )
            )
            outputs = [CaptionOutput.model_validate(row) for row in rows]
        return {o.chunk.chunk_id: o.caption.text for o in outputs if o.caption is not None}

    def during(self, revision_id: UUID, span: TimeRange) -> list[CaptionedChunk]:
        """P11 stores one row per final chunk, static skips included: enough to place a track."""
        with self.factory() as session:
            rows = session.scalars(
                select(CaptionOutputRecord.record)
                .where(
                    CaptionOutputRecord.index_revision_id == revision_id,
                    CaptionOutputRecord.t_start_abs < span.t_end_abs,
                    CaptionOutputRecord.t_end_abs > span.t_start_abs,
                )
                .order_by(CaptionOutputRecord.t_start_abs, CaptionOutputRecord.chunk_id)
            )
            outputs = [CaptionOutput.model_validate(row) for row in rows]
        return [
            CaptionedChunk(
                o.chunk.chunk_id,
                TimeRange(**{name: getattr(o.chunk, name) for name in TimeRange.model_fields}),
                o.caption.text if o.caption is not None else None,
            )
            for o in outputs
        ]


class PostgresSummaries:
    """P12 summaries (`SummaryStore`). The toolkit re-checks access on what it returns."""

    def __init__(self, factory: sessionmaker) -> None:
        self.factory = factory

    def find(self, level: SummaryLevel, scope: SearchScope) -> list[Summary]:
        query = select(SummaryRecord.record).where(
            SummaryRecord.level == level.value,
            SummaryRecord.index_revision_id.in_(scope.revision_ids),
            SummaryRecord.camera_id.in_(scope.camera_ids),
        )
        if scope.t_start_abs is not None:
            query = query.where(SummaryRecord.t_end_abs > scope.t_start_abs)
        if scope.t_end_abs is not None:
            query = query.where(SummaryRecord.t_start_abs < scope.t_end_abs)
        with self.factory() as session:
            rows = session.scalars(query.order_by(SummaryRecord.t_start_abs))
            return [Summary.model_validate(row) for row in rows]

    def get(self, revision_id: UUID, summary_id: UUID) -> Summary | None:
        with self.factory() as session:
            row = session.get(SummaryRecord, summary_id)
            if row is None or row.index_revision_id != revision_id:
                return None
            return Summary.model_validate(row.record)
