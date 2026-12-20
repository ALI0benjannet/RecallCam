"""P11 generated captions and explicit skipped-chunk coverage."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_caption_outputs"
down_revision = "0011_cancelled_questions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "caption_outputs",
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.String(100), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("caption_id", sa.Uuid(), nullable=True),
        sa.Column("t_start_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("t_end_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("schema_version", sa.String(16), server_default="1.0", nullable=False),
        sa.Column(
            "producer_version", sa.String(80), server_default="recallcam-app/0.1.0", nullable=False
        ),
        sa.PrimaryKeyConstraint("index_revision_id", "chunk_id", name="pk_caption_outputs"),
        sa.UniqueConstraint("caption_id", name="uq_caption_outputs_caption_id"),
        sa.ForeignKeyConstraint(
            ["video_id"],
            ["videos.video_id"],
            ondelete="CASCADE",
            name="fk_caption_outputs_video_id_videos",
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.camera_id"],
            ondelete="RESTRICT",
            name="fk_caption_outputs_camera_id_cameras",
        ),
        sa.CheckConstraint("t_end_abs > t_start_abs", name=op.f("ck_caption_outputs_period_valid")),
    )
    op.create_index("ix_caption_outputs_video_id", "caption_outputs", ["video_id"])
    op.create_index(
        "ix_caption_outputs_revision_start", "caption_outputs", ["index_revision_id", "t_start_abs"]
    )


def downgrade() -> None:
    op.drop_table("caption_outputs")
