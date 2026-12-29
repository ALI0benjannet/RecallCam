"""Independent camera scene text. Historical jobs keep their own snapshot."""

import sqlalchemy as sa
from alembic import op

revision = "0017_camera_scene_reference"
down_revision = "0016_processing_queue_wait"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "camera_scene_references",
        sa.Column(
            "camera_id",
            sa.Uuid(),
            sa.ForeignKey("cameras.camera_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(2000)),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("model_id", sa.Text()),
        sa.Column("model_version", sa.Text()),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade():
    op.drop_table("camera_scene_references")
