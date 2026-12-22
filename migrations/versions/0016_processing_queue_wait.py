"""P17 queue admission measurements; historical queue entries remain unknown."""

import sqlalchemy as sa
from alembic import op

revision = "0016_processing_queue_wait"
down_revision = "0015_standing_queries"
branch_labels = None
depends_on = None


def upgrade():
    # Add without a default first: never invent a queue timestamp for existing jobs.
    op.add_column("jobs", sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("jobs", "queued_at", server_default=sa.func.clock_timestamp())
    op.add_column("job_attempts", sa.Column("queue_wait_seconds", sa.Float(), nullable=True))
    op.create_check_constraint(
        op.f("ck_job_attempts_queue_wait_nonnegative"),
        "job_attempts",
        "queue_wait_seconds IS NULL OR queue_wait_seconds >= 0",
    )


def downgrade():
    op.drop_constraint(
        op.f("ck_job_attempts_queue_wait_nonnegative"), "job_attempts", type_="check"
    )
    op.drop_column("job_attempts", "queue_wait_seconds")
    op.drop_column("jobs", "queued_at")
