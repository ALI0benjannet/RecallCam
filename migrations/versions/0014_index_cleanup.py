"""P15 durable index destinations and retryable retirement cleanup."""

import sqlalchemy as sa
from alembic import op

revision = "0014_index_cleanup"
down_revision = "0013_processing_measurements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "index_collections",
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("collection", sa.String(200), nullable=False),
        sa.PrimaryKeyConstraint("index_revision_id", "collection", name="pk_index_collections"),
        sa.ForeignKeyConstraint(
            ["index_revision_id"],
            ["index_revisions.index_revision_id"],
            ondelete="CASCADE",
            name="fk_index_collections_index_revision_id_index_revisions",
        ),
    )
    op.create_table(
        "index_cleanup_tasks",
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("index_revision_id", name="pk_index_cleanup_tasks"),
        sa.ForeignKeyConstraint(
            ["index_revision_id"],
            ["index_revisions.index_revision_id"],
            ondelete="CASCADE",
            name="fk_index_cleanup_tasks_index_revision_id_index_revisions",
        ),
        sa.CheckConstraint(
            "attempts >= 0", name=op.f("ck_index_cleanup_tasks_attempts_nonnegative")
        ),
    )
    op.create_index(
        "ix_index_cleanup_tasks_due", "index_cleanup_tasks", ["completed_at", "next_attempt_at"]
    )


def downgrade() -> None:
    op.drop_table("index_cleanup_tasks")
    op.drop_table("index_collections")
