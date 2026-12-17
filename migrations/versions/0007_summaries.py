"""Hierarchical summaries of an index revision (P12)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_summaries"
down_revision = "0006_camera_configurations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "summaries",
        sa.Column("summary_id", sa.Uuid(), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("t_start_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("t_end_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column(
            "producer_version", sa.String(80), nullable=False, server_default="recallcam-app/0.1.0"
        ),
        sa.ForeignKeyConstraint(
            ["video_id"],
            ["videos.video_id"],
            name="fk_summaries_video_id_videos",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.camera_id"],
            name="fk_summaries_camera_id_cameras",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("summary_id", name="pk_summaries"),
        sa.CheckConstraint(
            "level IN ('TEN_MINUTES','HOUR','DAY')", name=op.f("ck_summaries_level_valid")
        ),
        sa.CheckConstraint("t_end_abs > t_start_abs", name=op.f("ck_summaries_period_valid")),
    )
    op.create_index(
        "ix_summaries_revision_level_start",
        "summaries",
        ["index_revision_id", "level", "t_start_abs"],
    )
    op.create_index("ix_summaries_video_id", "summaries", ["video_id"])


def downgrade() -> None:
    op.drop_index("ix_summaries_video_id", table_name="summaries")
    op.drop_index("ix_summaries_revision_level_start", table_name="summaries")
    op.drop_table("summaries")
