"""Durable explicit indexing jobs, stage history and worker publication outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_indexing_jobs"
down_revision = "0004_recording_retention"
branch_labels = None
depends_on = None


def record_columns():
    return [
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column(
            "producer_version", sa.String(80), nullable=False, server_default="recallcam-app/0.1.0"
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade():
    op.create_table(
        "jobs",
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "video_id",
            sa.Uuid(),
            sa.ForeignKey("videos.video_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("index_revision_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("enqueue_order", sa.BigInteger(), sa.Identity(), nullable=False, unique=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending_publication"),
        sa.Column("config_revision", sa.String(100), nullable=False),
        sa.Column("config_snapshot", JSONB(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("current_stage", sa.String(40)),
        sa.Column("last_error", sa.String(300)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        *record_columns(),
        sa.CheckConstraint(
            "status IN ('pending_publication', 'queued', 'running', 'failed', 'succeeded')",
            name="status_values",
        ),
    )
    op.create_index(
        "uq_jobs_active_video",
        "jobs",
        ["video_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending_publication', 'queued', 'running')"),
    )
    op.create_index("ix_jobs_status_enqueue_order", "jobs", ["status", "enqueue_order"])
    op.create_index("ix_jobs_video_created_at", "jobs", ["video_id", "created_at"])
    op.create_table(
        "job_stages",
        sa.Column(
            "job_id", sa.Uuid(), sa.ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("stage", sa.String(40), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("processed_units", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("total_units", sa.BigInteger()),
        sa.Column("unit", sa.String(24), nullable=False, server_default="records"),
        sa.Column("checkpoint", JSONB()),
        sa.Column("output_references", JSONB()),
        sa.Column("metrics", JSONB()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(300)),
        *record_columns(),
        sa.UniqueConstraint("job_id", "position", name="uq_job_stages_job_position"),
        sa.CheckConstraint("position >= 0 AND processed_units >= 0", name="progress_nonnegative"),
        sa.CheckConstraint(
            "total_units IS NULL OR total_units >= processed_units", name="total_valid"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')", name="status_values"
        ),
        sa.CheckConstraint(
            "stage IN ('prepare', 'perception', 'visual_embeddings', 'captions', "
            "'summaries', 'text_embeddings', 'finalize')",
            name="stage_values",
        ),
    )
    op.create_table(
        "job_attempts",
        sa.Column("attempt_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id", sa.Uuid(), sa.ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(120), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="running"),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(300)),
        *record_columns(),
        sa.UniqueConstraint("job_id", "attempt", name="uq_job_attempts_job_attempt"),
        sa.CheckConstraint("attempt >= 1", name="attempt_positive"),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="status_values"),
    )
    op.create_table(
        "outbox_events",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(),
            sa.ForeignKey("jobs.job_id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("delivery_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(300)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        *record_columns(),
        sa.CheckConstraint("delivery_attempts >= 0", name="attempts_nonnegative"),
    )
    op.create_index("ix_outbox_events_published_at", "outbox_events", ["published_at"])


def downgrade():
    op.drop_table("outbox_events")
    op.drop_table("job_attempts")
    op.drop_table("job_stages")
    op.drop_table("jobs")
