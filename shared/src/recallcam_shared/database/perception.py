"""Stored P08 tracks and P09 events. The caller owns the transaction."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.database.models import EventRecord, TrackRecord


def save_track(session: Session, track: Track) -> None:
    """Idempotent: a replay with the same revision, video and track ID replaces the row."""
    attributes = track.attributes
    session.merge(
        TrackRecord(
            index_revision_id=track.index_revision_id,
            video_id=track.video_id,
            track_id=track.track_id,
            camera_id=track.camera_id,
            object_class=track.object_class.value,
            t_start_abs=track.t_start_abs,
            t_end_abs=track.t_end_abs,
            confidence=track.confidence,
            upper_colour=attributes.upper_colour.value if attributes.upper_colour else None,
            lower_colour=attributes.lower_colour.value if attributes.lower_colour else None,
            colour=attributes.colour.value if attributes.colour else None,
            record=track.model_dump(mode="json", by_alias=True),
            schema_version=track.schema_version,
            producer_version=track.producer_version,
        )
    )


def save_event(session: Session, event: Event) -> None:
    """Idempotent: a replay with the same event ID replaces the row."""
    session.merge(
        EventRecord(
            event_id=event.event_id,
            video_id=event.video_id,
            camera_id=event.camera_id,
            index_revision_id=event.index_revision_id,
            configuration_id=event.configuration_id,
            event_type=event.event_type.value,
            track_id=event.track_id,
            line_id=event.line_id,
            zone_id=event.zone_id,
            t_abs=event.t_abs,
            t_end_abs=event.t_end_abs,
            confidence=event.confidence,
            record=event.model_dump(mode="json", by_alias=True),
            schema_version=event.schema_version,
            producer_version=event.producer_version,
        )
    )


def save_perception(session: Session, tracks: list[Track], events: list[Event]) -> None:
    for track in tracks:
        save_track(session, track)
    for event in events:
        save_event(session, event)


def load_tracks(session: Session, index_revision_id: UUID) -> list[Track]:
    rows = session.scalars(
        select(TrackRecord.record)
        .where(TrackRecord.index_revision_id == index_revision_id)
        .order_by(TrackRecord.video_id, TrackRecord.track_id)
    )
    return [Track.model_validate(row) for row in rows]


def load_events(session: Session, index_revision_id: UUID) -> list[Event]:
    rows = session.scalars(
        select(EventRecord.record)
        .where(EventRecord.index_revision_id == index_revision_id)
        .order_by(EventRecord.t_abs, EventRecord.event_id)
    )
    return [Event.model_validate(row) for row in rows]
