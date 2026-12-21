"""R14 saved rules, durable per-publication evaluation and private notification delivery."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_standing_queries"
down_revision = "0014_index_cleanup"
branch_labels = None
depends_on = None


def timestamps():
    return [
        sa.Column(n, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
        for n in ("created_at", "updated_at")
    ]


def upgrade():
    op.create_table(
        "watch_rules",
        sa.Column("rule_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "camera_id",
            sa.Uuid(),
            sa.ForeignKey("cameras.camera_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("timezone", sa.String(100), nullable=False),
        sa.Column("configuration", postgresql.JSONB(), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        *timestamps(),
        sa.CheckConstraint("version >= 1", name=op.f("ck_watch_rules_version_positive")),
    )
    op.create_table(
        "watch_evaluations",
        sa.Column(
            "rule_id",
            sa.Uuid(),
            sa.ForeignKey("watch_rules.rule_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("rule_version", sa.Integer(), primary_key=True),
        sa.Column(
            "index_revision_id",
            sa.Uuid(),
            sa.ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(300)),
        sa.Column("matches", sa.Integer(), server_default="0", nullable=False),
        *timestamps(),
        sa.CheckConstraint(
            "status IN ('pending','running','completed','skipped','failed')",
            name=op.f("ck_watch_evaluations_status_values"),
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND rule_version >= 1", name=op.f("ck_watch_evaluations_counters_valid")
        ),
    )
    op.create_index("ix_watch_evaluations_due", "watch_evaluations", ["status", "next_attempt_at"])
    op.create_table(
        "notifications",
        sa.Column("notification_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "rule_id",
            sa.Uuid(),
            sa.ForeignKey("watch_rules.rule_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column(
            "video_id",
            sa.Uuid(),
            sa.ForeignKey("videos.video_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "index_revision_id",
            sa.Uuid(),
            sa.ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("match_key", sa.String(64), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("email_status", sa.String(16), server_default="disabled", nullable=False),
        sa.Column("email_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "email_next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("email_error", sa.String(300)),
        *timestamps(),
        sa.UniqueConstraint(
            "rule_id", "rule_version", "match_key", name="uq_notifications_rule_match"
        ),
        sa.CheckConstraint(
            "email_status IN ('disabled','pending','sent','failed')",
            name=op.f("ck_notifications_email_status_values"),
        ),
    )
    op.create_index("ix_notifications_user_created", "notifications", ["user_id", "created_at"])


def downgrade():
    op.drop_table("notifications")
    op.drop_table("watch_evaluations")
    op.drop_table("watch_rules")
