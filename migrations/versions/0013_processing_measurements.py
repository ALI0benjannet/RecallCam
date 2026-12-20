"""P17 durable per-attempt processing measurement snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_processing_measurements"
down_revision = "0012_caption_outputs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "processing_measurements",
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("attempt_id", name="pk_processing_measurements"),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["job_attempts.attempt_id"],
            ondelete="CASCADE",
            name="fk_processing_measurements_attempt_id_job_attempts",
        ),
    )


def downgrade() -> None:
    op.drop_table("processing_measurements")
