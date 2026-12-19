"""P08 tracks and P09 events of an index revision, for SQL counts and event search."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_tracks_and_events"
down_revision = "0008_publication_catalogue"
branch_labels = None
depends_on = None


def record_columns():
    return [
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column(
            "producer_version", sa.String(80), nullable=False, server_default="recallcam-app/0.1.0"
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "tracks",
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("object_class", sa.String(24), nullable=False),
        sa.Column("t_start_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("t_end_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("upper_colour", sa.String(16), nullable=True),
        sa.Column("lower_colour", sa.String(16), nullable=True),
        sa.Column("colour", sa.String(16), nullable=True),
        *record_columns(),
        sa.ForeignKeyConstraint(
            ["video_id"], ["videos.video_id"], name="fk_tracks_video_id_videos", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.camera_id"],
            name="fk_tracks_camera_id_cameras",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("index_revision_id", "video_id", "track_id", name="pk_tracks"),
        sa.CheckConstraint("track_id >= 0", name=op.f("ck_tracks_track_id_nonnegative")),
        sa.CheckConstraint("t_end_abs > t_start_abs", name=op.f("ck_tracks_period_valid")),
    )
    op.create_index(
        "ix_tracks_revision_class_start",
        "tracks",
        ["index_revision_id", "object_class", "t_start_abs"],
    )
    op.create_index("ix_tracks_camera_start", "tracks", ["camera_id", "t_start_abs"])
    op.create_index("ix_tracks_video_id", "tracks", ["video_id"])

    op.create_table(
        "events",
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("camera_id", sa.Uuid(), nullable=False),
        sa.Column("index_revision_id", sa.Uuid(), nullable=False),
        sa.Column("configuration_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(16), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("line_id", sa.Uuid(), nullable=True),
        sa.Column("zone_id", sa.Uuid(), nullable=True),
        sa.Column("t_abs", sa.DateTime(timezone=True), nullable=False),
        sa.Column("t_end_abs", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        *record_columns(),
        sa.ForeignKeyConstraint(
            ["video_id"], ["videos.video_id"], name="fk_events_video_id_videos", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.camera_id"],
            name="fk_events_camera_id_cameras",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("event_id", name="pk_events"),
        sa.CheckConstraint(
            "event_type IN ('ENTRY','EXIT','ZONE_ENTER','ZONE_EXIT','STOP','DWELL','LOITERING')",
            name=op.f("ck_events_event_type_valid"),
        ),
        sa.CheckConstraint(
            "t_end_abs IS NULL OR t_end_abs > t_abs", name=op.f("ck_events_period_valid")
        ),
    )
    op.create_index(
        "ix_events_revision_type_time", "events", ["index_revision_id", "event_type", "t_abs"]
    )
    op.create_index("ix_events_camera_type_time", "events", ["camera_id", "event_type", "t_abs"])
    op.create_index(
        "ix_events_revision_track", "events", ["index_revision_id", "video_id", "track_id"]
    )
    op.create_index("ix_events_video_id", "events", ["video_id"])


def downgrade() -> None:
    for name in (
        "ix_events_video_id",
        "ix_events_revision_track",
        "ix_events_camera_type_time",
        "ix_events_revision_type_time",
    ):
        op.drop_index(name, table_name="events")
    op.drop_table("events")
    for name in ("ix_tracks_video_id", "ix_tracks_camera_start", "ix_tracks_revision_class_start"):
        op.drop_index(name, table_name="tracks")
    op.drop_table("tracks")
