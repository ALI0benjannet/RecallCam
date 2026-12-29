"""Application metadata, summaries and question history; index tables follow later."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class VersionedRecord:
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0", server_default="1.0")
    producer_version: Mapped[str] = mapped_column(
        String(80), default="recallcam-app/0.1.0", server_default="recallcam-app/0.1.0"
    )


class TimestampedRecord:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('operator', 'supervisor', 'administrator')", name="role_values"),
        CheckConstraint("auth_version >= 0", name="auth_version_nonnegative"),
        CheckConstraint("email = lower(email)", name="email_normalized"),
        Index("ix_users_role_is_active", "role", "is_active"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(24))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    auth_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )


class Camera(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "cameras"
    __table_args__ = (Index("ix_cameras_is_active_name", "is_active", "name"),)

    camera_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120))
    location: Mapped[str | None] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )


class CameraSceneReference(TimestampedRecord, Base):
    """Current text or a cleared version marker for optimistic concurrency."""

    __tablename__ = "camera_scene_references"

    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(String(2000))
    method: Mapped[str] = mapped_column(String(16))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    model_id: Mapped[str | None] = mapped_column(Text)
    model_version: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )


class CameraConfiguration(VersionedRecord, Base):
    """Immutable line/zone geometry version; edits append a new version (task P07)."""

    __tablename__ = "camera_configurations"
    __table_args__ = (
        UniqueConstraint("camera_id", "version", name="uq_camera_configurations_camera_version"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "reference_width > 0 AND reference_height > 0", name="reference_size_positive"
        ),
        Index("ix_camera_configurations_reference_video_id", "reference_video_id"),
    )

    configuration_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    version: Mapped[int] = mapped_column(Integer)
    # P01 CameraLine/CameraZone records: {"lines": [...], "zones": [...]}.
    geometry: Mapped[dict] = mapped_column(JSONB)
    reference_frame_id: Mapped[UUID] = mapped_column(Uuid)
    # The reference recording may later be deleted; normalized geometry remains valid.
    reference_video_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("videos.video_id", ondelete="SET NULL")
    )
    reference_width: Mapped[int] = mapped_column(Integer)
    reference_height: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditEvent(VersionedRecord, Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_occurred_at", "occurred_at"),
        Index("ix_audit_events_actor_id_occurred_at", "actor_id", "occurred_at"),
    )

    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    actor_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(100))
    resource_type: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str | None] = mapped_column(String(100))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class Video(VersionedRecord, TimestampedRecord, Base):
    """Stored recordings only. Indexing jobs and their states are deliberately separate."""

    __tablename__ = "videos"
    __table_args__ = (
        CheckConstraint("expected_byte_size > 0", name="expected_size_positive"),
        CheckConstraint("byte_size IS NULL OR byte_size > 0", name="size_positive"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0", name="duration_positive"
        ),
        CheckConstraint("width IS NULL OR width > 0", name="width_positive"),
        CheckConstraint("height IS NULL OR height > 0", name="height_positive"),
        CheckConstraint("frame_rate IS NULL OR frame_rate > 0", name="frame_rate_positive"),
        CheckConstraint(
            "recording_end IS NULL OR recording_end > recording_start", name="timeline_order"
        ),
        CheckConstraint(
            "upload_state IN ('pending', 'uploading', 'ready', 'failed', 'deleting')",
            name="upload_state_values",
        ),
        CheckConstraint(
            "metadata_state IN ('pending', 'ready', 'failed')", name="metadata_state_values"
        ),
        CheckConstraint(
            "thumbnail_state IN ('pending', 'ready', 'failed')", name="thumbnail_state_values"
        ),
        CheckConstraint(
            "upload_state != 'ready' OR (object_key IS NOT NULL AND byte_size IS NOT NULL "
            "AND metadata_state = 'ready' AND recording_end IS NOT NULL)",
            name="ready_has_source",
        ),
        Index("ix_videos_camera_recording_start", "camera_id", "recording_start"),
        Index("ix_videos_upload_state_created_at", "upload_state", "created_at"),
        Index(
            "ix_videos_retention_ready",
            "recording_end",
            "video_id",
            postgresql_where=text("upload_state = 'ready'"),
        ),
        Index(
            "ix_videos_retention_pending",
            "updated_at",
            "video_id",
            postgresql_where=text(
                "upload_state = 'deleting' AND retention_policy_revision IS NOT NULL"
            ),
        ),
    )
    video_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    uploaded_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    expected_byte_size: Mapped[int] = mapped_column(BigInteger)
    byte_size: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    source_bucket: Mapped[str] = mapped_column(String(200))
    object_key: Mapped[str | None] = mapped_column(String(512))
    upload_state: Mapped[str] = mapped_column(
        String(24), default="pending", server_default="pending"
    )
    metadata_state: Mapped[str] = mapped_column(
        String(24), default="pending", server_default="pending"
    )
    thumbnail_state: Mapped[str] = mapped_column(
        String(24), default="pending", server_default="pending"
    )
    upload_attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    upload_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retention_policy_revision: Mapped[int | None] = mapped_column(Integer)
    recording_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recording_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recording_timezone: Mapped[str] = mapped_column(String(100))
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    frame_rate: Mapped[float | None] = mapped_column(Float)
    video_codec: Mapped[str | None] = mapped_column(String(80))
    last_error: Mapped[str | None] = mapped_column(String(300))


class Artifact(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("video_id", "object_key", name="uq_artifacts_video_object_key"),
        CheckConstraint("byte_size > 0", name="size_positive"),
        Index("ix_artifacts_video_id_kind", "video_id", "kind"),
        Index(
            "uq_artifacts_playback_video",
            "video_id",
            unique=True,
            postgresql_where=text("kind = 'playback'"),
        ),
    )
    artifact_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    bucket: Mapped[str] = mapped_column(String(200))
    object_key: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(100))
    byte_size: Mapped[int] = mapped_column(BigInteger)


class MediaJob(VersionedRecord, TimestampedRecord, Base):
    """Explicit playback preparation only; this is not an indexing job."""

    __tablename__ = "media_jobs"
    __table_args__ = (
        CheckConstraint("kind = 'prepare_playback'", name="kind_values"),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')", name="status_values"
        ),
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index("ix_media_jobs_status_created_at", "status", "created_at"),
        Index("ix_media_jobs_video_created_at", "video_id", "created_at"),
        Index(
            "uq_media_jobs_active_video",
            "video_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    job_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    requested_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(
        String(40), default="prepare_playback", server_default="prepare_playback"
    )
    status: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued")
    stage: Mapped[str] = mapped_column(String(40), default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_sha256: Mapped[str] = mapped_column(String(64))
    settings: Mapped[dict] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))


class RetentionPolicy(VersionedRecord, TimestampedRecord, Base):
    """One global policy; migration seeds it with enforcement disabled."""

    __tablename__ = "retention_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("retention_days BETWEEN 1 AND 3650", name="retention_days_range"),
        CheckConstraint("revision >= 1", name="revision_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="false")
    retention_days: Mapped[int] = mapped_column(Integer, server_default="30")
    revision: Mapped[int] = mapped_column(Integer, server_default="1")


class IndexingJob(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("video_id", "index_revision_id", name="uq_jobs_video_revision"),
        CheckConstraint(
            "status IN ('pending_publication', 'queued', 'running', 'failed', 'succeeded')",
            name="status_values",
        ),
        Index(
            "uq_jobs_active_video",
            "video_id",
            unique=True,
            postgresql_where=text("status IN ('pending_publication', 'queued', 'running')"),
        ),
        Index("ix_jobs_status_enqueue_order", "status", "enqueue_order"),
        Index("ix_jobs_video_created_at", "video_id", "created_at"),
    )
    job_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    requested_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid, unique=True, default=uuid4)
    enqueue_order: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    status: Mapped[str] = mapped_column(
        String(24), default="pending_publication", server_default="pending_publication"
    )
    config_revision: Mapped[str] = mapped_column(String(100))
    config_snapshot: Mapped[dict] = mapped_column(JSONB)
    source_sha256: Mapped[str] = mapped_column(String(64))
    current_stage: Mapped[str | None] = mapped_column(String(40))
    last_error: Mapped[str | None] = mapped_column(String(300))
    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobStage(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "job_stages"
    __table_args__ = (
        UniqueConstraint("job_id", "position", name="uq_job_stages_job_position"),
        CheckConstraint("position >= 0 AND processed_units >= 0", name="progress_nonnegative"),
        CheckConstraint(
            "total_units IS NULL OR (total_units >= processed_units)", name="total_valid"
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')", name="status_values"
        ),
        CheckConstraint(
            "stage IN ('prepare', 'perception', 'visual_embeddings', 'captions', "
            "'summaries', 'text_embeddings', 'finalize')",
            name="stage_values",
        ),
    )
    job_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(String(40), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    processed_units: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    total_units: Mapped[int | None] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(String(24), default="records", server_default="records")
    checkpoint: Mapped[dict | None] = mapped_column(JSONB)
    output_references: Mapped[dict | None] = mapped_column(JSONB)
    metrics: Mapped[dict | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))


class JobAttempt(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "job_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt", name="uq_job_attempts_job_attempt"),
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        CheckConstraint(
            "queue_wait_seconds IS NULL OR queue_wait_seconds >= 0", name="queue_wait_nonnegative"
        ),
        CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="status_values"),
    )
    attempt_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("jobs.job_id", ondelete="CASCADE"))
    attempt: Mapped[int] = mapped_column(Integer)
    queue_wait_seconds: Mapped[float | None] = mapped_column(Float)
    worker_id: Mapped[str] = mapped_column(String(120))
    claim_token: Mapped[UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(24), default="running", server_default="running")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))


class ProcessingMeasurement(TimestampedRecord, Base):
    """One replaceable, validated measurement snapshot per indexing attempt."""

    __tablename__ = "processing_measurements"
    attempt_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("job_attempts.attempt_id", ondelete="CASCADE"), primary_key=True
    )
    report: Mapped[dict] = mapped_column(JSONB)


class OutboxEvent(VersionedRecord, TimestampedRecord, Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("delivery_attempts >= 0", name="attempts_nonnegative"),
        Index("ix_outbox_events_published_at", "published_at"),
    )
    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("jobs.job_id", ondelete="CASCADE"), unique=True
    )
    payload: Mapped[dict] = mapped_column(JSONB)
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(300))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TrackRecord(VersionedRecord, Base):
    """One P08 track of an index revision. `record` is the P01 Track contract."""

    __tablename__ = "tracks"
    __table_args__ = (
        CheckConstraint("track_id >= 0", name="track_id_nonnegative"),
        CheckConstraint("t_end_abs > t_start_abs", name="period_valid"),
        Index("ix_tracks_revision_class_start", "index_revision_id", "object_class", "t_start_abs"),
        Index("ix_tracks_camera_start", "camera_id", "t_start_abs"),
        Index("ix_tracks_video_id", "video_id"),
    )

    index_revision_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    video_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    object_class: Mapped[str] = mapped_column(String(24))
    t_start_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    t_end_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confidence: Mapped[float] = mapped_column(Float)
    upper_colour: Mapped[str | None] = mapped_column(String(16))
    lower_colour: Mapped[str | None] = mapped_column(String(16))
    colour: Mapped[str | None] = mapped_column(String(16))
    record: Mapped[dict] = mapped_column(JSONB)


class EventRecord(VersionedRecord, Base):
    """One P09 event of an index revision. `record` is the P01 Event contract."""

    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('ENTRY','EXIT','ZONE_ENTER','ZONE_EXIT','STOP','DWELL','LOITERING')",
            name="event_type_valid",
        ),
        CheckConstraint("t_end_abs IS NULL OR t_end_abs > t_abs", name="period_valid"),
        Index("ix_events_revision_type_time", "index_revision_id", "event_type", "t_abs"),
        Index("ix_events_camera_type_time", "camera_id", "event_type", "t_abs"),
        Index("ix_events_revision_track", "index_revision_id", "video_id", "track_id"),
        Index("ix_events_video_id", "video_id"),
    )

    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    # Deleting a recording removes its tracks and events.
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid)
    configuration_id: Mapped[UUID] = mapped_column(Uuid)
    event_type: Mapped[str] = mapped_column(String(16))
    track_id: Mapped[int] = mapped_column(Integer)
    line_id: Mapped[UUID | None] = mapped_column(Uuid)
    zone_id: Mapped[UUID | None] = mapped_column(Uuid)
    t_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    t_end_abs: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confidence: Mapped[float] = mapped_column(Float)
    record: Mapped[dict] = mapped_column(JSONB)


class CaptionOutputRecord(VersionedRecord, Base):
    """One generated caption or explicit static skip for each final chunk."""

    __tablename__ = "caption_outputs"
    __table_args__ = (
        CheckConstraint("t_end_abs > t_start_abs", name="period_valid"),
        Index("ix_caption_outputs_video_id", "video_id"),
        Index("ix_caption_outputs_revision_start", "index_revision_id", "t_start_abs"),
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    chunk_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    caption_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    t_start_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    t_end_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    record: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SummaryRecord(VersionedRecord, Base):
    """One P12 summary of an index revision. `record` is the P01 Summary contract."""

    __tablename__ = "summaries"
    __table_args__ = (
        CheckConstraint("level IN ('TEN_MINUTES','HOUR','DAY')", name="level_valid"),
        CheckConstraint("t_end_abs > t_start_abs", name="period_valid"),
        Index("ix_summaries_revision_level_start", "index_revision_id", "level", "t_start_abs"),
        Index("ix_summaries_video_id", "video_id"),
    )

    summary_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    # Deleting a recording removes its summaries.
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid)
    level: Mapped[str] = mapped_column(String(16))
    t_start_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    t_end_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    record: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QueryLog(VersionedRecord, Base):
    """One question and its result (R13). Written before any search starts."""

    __tablename__ = "queries"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING','ANSWERED','NOT_FOUND','EVIDENCE_ONLY','FAILED','REJECTED',"
            "'ERROR','CANCELLED')",
            name="status_values",
        ),
        Index("ix_queries_asked_at", "asked_at"),
        Index("ix_queries_user_id_asked_at", "user_id", "asked_at"),
    )

    query_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="SET NULL")
    )
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purpose: Mapped[str] = mapped_column(String(300))
    question: Mapped[str] = mapped_column(Text)
    # Limits chosen in the interface: {"camera_ids": [...], "t_start_abs": ..., "t_end_abs": ...}.
    limits: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING", server_default="RUNNING")
    plan: Mapped[dict | None] = mapped_column(JSONB)  # R01 QueryPlan
    # Answer, rejection or error message. Cleared when a returned recording is deleted.
    text: Mapped[str | None] = mapped_column(Text)
    rejection_code: Mapped[str | None] = mapped_column(String(40))
    confidence: Mapped[float | None] = mapped_column(Float)
    answer_count: Mapped[int | None] = mapped_column(Integer)  # R01 Answer.count (Q2)
    failure: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(200))
    prompt_version: Mapped[str | None] = mapped_column(String(80))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    evidence_removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QueryClip(Base):
    """One clip returned to the user. The row outlives the recording, for the audit (P5)."""

    __tablename__ = "query_clips"
    __table_args__ = (
        CheckConstraint("t_end_abs > t_start_abs", name="period_valid"),
        Index("ix_query_clips_video_id", "video_id"),
    )

    query_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("queries.query_id", ondelete="CASCADE"), primary_key=True
    )
    clip_id: Mapped[str] = mapped_column(String(16), primary_key=True)  # c1, c2...
    position: Mapped[int] = mapped_column(Integer)
    cited: Mapped[bool] = mapped_column(Boolean)
    video_id: Mapped[UUID] = mapped_column(Uuid)  # no foreign key: it may be deleted later
    camera_id: Mapped[UUID] = mapped_column(Uuid)
    index_revision_id: Mapped[UUID] = mapped_column(Uuid)
    t_start: Mapped[float] = mapped_column(Float)
    t_end: Mapped[float] = mapped_column(Float)
    t_start_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    t_end_abs: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The R08 Citation contract, with its caption. Cleared when the recording is deleted.
    record: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class QueryToolCall(Base):
    """What the agent ran to answer (R08 ToolTrace)."""

    __tablename__ = "query_tool_calls"

    query_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("queries.query_id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    arguments: Mapped[str] = mapped_column(Text)  # raw text written by the model
    outcome: Mapped[str] = mapped_column(String(24))
    evidence_ids: Mapped[list] = mapped_column(JSONB)
    count: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)


class QueryFeedback(TimestampedRecord, Base):
    """A user's verdict on the answer or one clip, for evaluation and re-ranker tuning."""

    __tablename__ = "query_feedback"
    __table_args__ = (
        CheckConstraint("verdict IN ('correct','wrong')", name="verdict_values"),
        Index("ix_query_feedback_updated_at", "updated_at"),
    )

    query_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("queries.query_id", ondelete="CASCADE"), primary_key=True
    )
    target: Mapped[str] = mapped_column(String(16), primary_key=True)  # "answer" or a clip ID
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True
    )
    verdict: Mapped[str] = mapped_column(String(8))


class IndexRevision(VersionedRecord, TimestampedRecord, Base):
    """Staged source snapshot and publication history for one job revision."""

    __tablename__ = "index_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["video_id", "index_revision_id"],
            ["jobs.video_id", "jobs.index_revision_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("video_id", "index_revision_id", name="uq_index_revisions_video_revision"),
        CheckConstraint(
            "state IN ('staged', 'published', 'superseded', 'revoked')", name="state_values"
        ),
        CheckConstraint(
            "state NOT IN ('published', 'superseded') OR "
            "(validation IS NOT NULL AND published_at IS NOT NULL "
            "AND validation @> '{\"valid\": true}'::jsonb "
            "AND (validation->>'video_id') IS NOT DISTINCT FROM video_id::text "
            "AND (validation->>'index_revision_id') IS NOT DISTINCT FROM index_revision_id::text)",
            name="published_validated",
        ),
        Index(
            "uq_index_revisions_published_video",
            "video_id",
            unique=True,
            postgresql_where=text("state = 'published'"),
        ),
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    video_id: Mapped[UUID] = mapped_column(Uuid)
    camera_id: Mapped[UUID] = mapped_column(Uuid)
    source_sha256: Mapped[str] = mapped_column(String(64))
    source_bucket: Mapped[str] = mapped_column(String(200))
    source_key: Mapped[str] = mapped_column(String(512))
    config_revision: Mapped[str] = mapped_column(String(100))
    recording_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recording_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16), default="staged", server_default="staged")
    validation: Mapped[dict | None] = mapped_column(JSONB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IndexCollection(Base):
    """Persisted before any P13 external write; survives failures until video deletion."""

    __tablename__ = "index_collections"
    index_revision_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE"), primary_key=True
    )
    collection: Mapped[str] = mapped_column(String(200), primary_key=True)


class IndexCleanupTask(TimestampedRecord, Base):
    __tablename__ = "index_cleanup_tasks"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index("ix_index_cleanup_tasks_due", "completed_at", "next_attempt_at"),
    )
    index_revision_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE"), primary_key=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))


class PublishedIndex(TimestampedRecord, Base):
    """At most one published revision per recording, with database-enforced ownership."""

    __tablename__ = "published_indexes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["video_id", "index_revision_id"],
            ["index_revisions.video_id", "index_revisions.index_revision_id"],
            ondelete="CASCADE",
        ),
    )
    video_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"), primary_key=True
    )
    index_revision_id: Mapped[UUID] = mapped_column(Uuid, unique=True)


class WatchRule(TimestampedRecord, Base):
    __tablename__ = "watch_rules"
    __table_args__ = (CheckConstraint("version >= 1", name="version_positive"),)
    rule_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.user_id", ondelete="CASCADE"))
    camera_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("cameras.camera_id", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    timezone: Mapped[str] = mapped_column(String(100))
    configuration: Mapped[dict] = mapped_column(JSONB)
    plan: Mapped[dict] = mapped_column(JSONB)


class WatchEvaluation(TimestampedRecord, Base):
    __tablename__ = "watch_evaluations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','completed','skipped','failed')", name="status_values"
        ),
        CheckConstraint("attempts >= 0 AND rule_version >= 1", name="counters_valid"),
        Index("ix_watch_evaluations_due", "status", "next_attempt_at"),
    )
    rule_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("watch_rules.rule_id", ondelete="CASCADE"), primary_key=True
    )
    rule_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    index_revision_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))
    matches: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class Notification(TimestampedRecord, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "rule_id", "rule_version", "match_key", name="uq_notifications_rule_match"
        ),
        CheckConstraint(
            "email_status IN ('disabled','pending','sent','failed')", name="email_status_values"
        ),
        Index("ix_notifications_user_created", "user_id", "created_at"),
    )
    notification_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.user_id", ondelete="CASCADE"))
    rule_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("watch_rules.rule_id", ondelete="CASCADE")
    )
    rule_version: Mapped[int] = mapped_column(Integer)
    video_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("videos.video_id", ondelete="CASCADE"))
    index_revision_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("index_revisions.index_revision_id", ondelete="CASCADE")
    )
    match_key: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSONB)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_status: Mapped[str] = mapped_column(
        String(16), default="disabled", server_default="disabled"
    )
    email_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    email_next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    email_error: Mapped[str | None] = mapped_column(String(300))
