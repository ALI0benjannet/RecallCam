"""Versioned P01 camera line/zone configurations for perception events (P07)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_camera_configurations"
down_revision = "0005_indexing_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "camera_configurations",
        sa.Column("configuration_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("geometry", postgresql.JSONB(), nullable=False),
        sa.Column("reference_frame_id", sa.Uuid(), nullable=False),
        sa.Column("reference_video_id", sa.Uuid(), nullable=True),
        sa.Column("reference_width", sa.Integer(), nullable=False),
        sa.Column("reference_height", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column(
            "producer_version", sa.String(80), nullable=False, server_default="recallcam-app/0.1.0"
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.camera_id"],
            name="fk_camera_configurations_camera_id_cameras",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reference_video_id"],
            ["videos.video_id"],
            name="fk_camera_configurations_reference_video_id_videos",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.user_id"],
            name="fk_camera_configurations_created_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("configuration_id", name="pk_camera_configurations"),
        sa.UniqueConstraint("camera_id", "version", name="uq_camera_configurations_camera_version"),
        sa.CheckConstraint("version >= 1", name=op.f("ck_camera_configurations_version_positive")),
        sa.CheckConstraint(
            "reference_width > 0 AND reference_height > 0",
            name=op.f("ck_camera_configurations_reference_size_positive"),
        ),
    )
    # Supports SET NULL when a reference recording is deleted.
    op.create_index(
        "ix_camera_configurations_reference_video_id",
        "camera_configurations",
        ["reference_video_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_camera_configurations_reference_video_id", table_name="camera_configurations")
    op.drop_table("camera_configurations")
