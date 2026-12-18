"""P15 staged revision catalogue. No existing job becomes published automatically."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_publication_catalogue"
down_revision = "0007_summaries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_jobs_video_revision", "jobs", ["video_id", "index_revision_id"])
    op.create_table(
        "index_revisions",
        sa.Column("index_revision_id", sa.Uuid(), primary_key=True),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("source_bucket", sa.String(200), nullable=False),
        sa.Column("source_key", sa.String(512), nullable=False),
        sa.Column("config_revision", sa.String(100), nullable=False),
        sa.Column("recording_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recording_end", sa.DateTime(timezone=True)),
        sa.Column("state", sa.String(16), nullable=False, server_default="staged"),
        sa.Column("validation", postgresql.JSONB()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("superseded_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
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
        sa.ForeignKeyConstraint(
            ["video_id", "index_revision_id"],
            ["jobs.video_id", "jobs.index_revision_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "video_id", "index_revision_id", name="uq_index_revisions_video_revision"
        ),
        sa.CheckConstraint(
            "state IN ('staged', 'published', 'superseded', 'revoked')", name="state_values"
        ),
        sa.CheckConstraint(
            "state NOT IN ('published', 'superseded') OR "
            "(validation IS NOT NULL AND published_at IS NOT NULL "
            "AND validation @> '{\"valid\": true}'::jsonb "
            "AND (validation->>'video_id') IS NOT DISTINCT FROM video_id::text "
            "AND (validation->>'index_revision_id') IS NOT DISTINCT FROM index_revision_id::text)",
            name="published_validated",
        ),
    )
    op.create_index(
        "uq_index_revisions_published_video",
        "index_revisions",
        ["video_id"],
        unique=True,
        postgresql_where=sa.text("state = 'published'"),
    )
    op.create_table(
        "published_indexes",
        sa.Column(
            "video_id",
            sa.Uuid(),
            sa.ForeignKey("videos.video_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("index_revision_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["video_id", "index_revision_id"],
            ["index_revisions.video_id", "index_revisions.index_revision_id"],
            ondelete="CASCADE",
        ),
    )
    # Stage metadata only. A succeeded legacy job is not evidence of an actual valid index.
    op.execute("""
        INSERT INTO index_revisions (index_revision_id, video_id, camera_id, source_sha256,
            source_bucket, source_key, config_revision, recording_start, recording_end)
        SELECT j.index_revision_id, j.video_id, v.camera_id, j.source_sha256,
            v.source_bucket, v.object_key, j.config_revision, v.recording_start, v.recording_end
        FROM jobs j JOIN videos v ON v.video_id = j.video_id
        WHERE v.object_key IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_table("published_indexes")
    op.drop_index("uq_index_revisions_published_video", table_name="index_revisions")
    op.drop_table("index_revisions")
    op.drop_constraint("uq_jobs_video_revision", "jobs", type_="unique")
