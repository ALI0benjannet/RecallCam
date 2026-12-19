"""Stopped questions are recorded as CANCELLED; answers keep their Q2 count (R01 1.0)."""

import sqlalchemy as sa
from alembic import op

revision = "0010_cancelled_questions"
down_revision = "0009_query_history"
branch_labels = None
depends_on = None

OLD = "status IN ('RUNNING','ANSWERED','NOT_FOUND','EVIDENCE_ONLY','FAILED','REJECTED','ERROR')"
NEW = (
    "status IN ('RUNNING','ANSWERED','NOT_FOUND','EVIDENCE_ONLY','FAILED','REJECTED','ERROR',"
    "'CANCELLED')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_queries_status_values"), "queries", type_="check")
    op.create_check_constraint(op.f("ck_queries_status_values"), "queries", NEW)
    op.add_column("queries", sa.Column("answer_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("queries", "answer_count")
    op.execute("UPDATE queries SET status = 'ERROR' WHERE status = 'CANCELLED'")
    op.drop_constraint(op.f("ck_queries_status_values"), "queries", type_="check")
    op.create_check_constraint(op.f("ck_queries_status_values"), "queries", OLD)
