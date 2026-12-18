"""Questions, returned clips, tool calls and feedback (R13)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_query_history"
down_revision = "0008_publication_catalogue"
branch_labels = None
depends_on = None

NOW = sa.func.now()


def moment(name: str, *, nullable: bool = False, default=None) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=default)


def query_key(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["query_id"],
        ["queries.query_id"],
        name=f"fk_{table}_query_id_queries",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "queries",
        sa.Column("query_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()),
        moment("asked_at", default=NOW),
        moment("finished_at", nullable=True),
        sa.Column("purpose", sa.String(300), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("limits", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="RUNNING"),
        sa.Column("plan", postgresql.JSONB()),
        sa.Column("text", sa.Text()),
        sa.Column("rejection_code", sa.String(40)),
        sa.Column("confidence", sa.Float()),
        sa.Column("failure", sa.String(40)),
        sa.Column("model", sa.String(200)),
        sa.Column("prompt_version", sa.String(80)),
        sa.Column("latency_ms", sa.Integer()),
        moment("evidence_removed_at", nullable=True),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column(
            "producer_version", sa.String(80), nullable=False, server_default="recallcam-app/0.1.0"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], name="fk_queries_user_id_users", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("query_id", name="pk_queries"),
        sa.CheckConstraint(
            "status IN ('RUNNING','ANSWERED','NOT_FOUND','EVIDENCE_ONLY','FAILED','REJECTED',"
            "'ERROR')",
            name=op.f("ck_queries_status_values"),
        ),
    )
    op.create_index("ix_queries_asked_at", "queries", ["asked_at"])
    op.create_index("ix_queries_user_id_asked_at", "queries", ["user_id", "asked_at"])

    op.create_table(
        "query_clips",
        sa.Column("query_id", sa.Uuid(), nullable=False),
        sa.Column("clip_id", sa.String(16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("cited", sa.Boolean(), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("t_start", sa.Float(), nullable=False),
        sa.Column("t_end", sa.Float(), nullable=False),
        moment("t_start_abs"),
        moment("t_end_abs"),
        sa.Column("record", postgresql.JSONB()),
        query_key("query_clips"),
        sa.PrimaryKeyConstraint("query_id", "clip_id", name="pk_query_clips"),
        sa.CheckConstraint("t_end_abs > t_start_abs", name=op.f("ck_query_clips_period_valid")),
    )
    op.create_index("ix_query_clips_video_id", "query_clips", ["video_id"])

    op.create_table(
        "query_tool_calls",
        sa.Column("query_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("arguments", sa.Text(), nullable=False),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column("evidence_ids", postgresql.JSONB(), nullable=False),
        sa.Column("count", sa.Integer()),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        query_key("query_tool_calls"),
        sa.PrimaryKeyConstraint("query_id", "position", name="pk_query_tool_calls"),
    )

    op.create_table(
        "query_feedback",
        sa.Column("query_id", sa.Uuid(), nullable=False),
        sa.Column("target", sa.String(16), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("verdict", sa.String(8), nullable=False),
        moment("created_at", default=NOW),
        moment("updated_at", default=NOW),
        query_key("query_feedback"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            name="fk_query_feedback_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("query_id", "target", "user_id", name="pk_query_feedback"),
        sa.CheckConstraint(
            "verdict IN ('correct','wrong')", name=op.f("ck_query_feedback_verdict_values")
        ),
    )
    op.create_index("ix_query_feedback_updated_at", "query_feedback", ["updated_at"])


def downgrade() -> None:
    for table in ("query_feedback", "query_tool_calls", "query_clips", "queries"):
        op.drop_table(table)
