"""P08/P09 tracks and events in PostgreSQL: idempotent saves, SQL counts and deletion."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import func, select

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.database.models import Camera, EventRecord, TrackRecord, Video
from recallcam_shared.database.perception import load_events, load_tracks, save_perception

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"


def recording(session):
    camera = Camera(name="Entrance", timezone="UTC")
    session.add(camera)
    session.flush()
    start = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    video = Video(
        camera_id=camera.camera_id,
        title="Entrance",
        original_filename="entrance.mp4",
        content_type="video/mp4",
        expected_byte_size=100,
        byte_size=100,
        sha256="c" * 64,
        source_bucket="test",
        object_key=f"videos/{uuid4()}/original.mp4",
        recording_start=start,
        recording_end=start + timedelta(minutes=5),
        recording_timezone="UTC",
        upload_state="ready",
        metadata_state="ready",
        duration_seconds=300,
        width=640,
        height=480,
        frame_rate=25,
    )
    session.add(video)
    session.flush()
    return camera, video


def records(camera, video, revision):
    """The P01 fixture track and events re-scoped to this recording."""
    scope = {"video_id": str(video.video_id), "camera_id": str(camera.camera_id)}
    scope["index_revision_id"] = str(revision)

    def rescope(item):
        item = {**item, **scope}
        if "chunk_ids" in item:
            item["chunk_ids"] = [f"{video.video_id}-{c[-6:]}" for c in item["chunk_ids"]]
        if "event_id" in item:
            # Event IDs are revision-scoped, as P09 derives them (UUIDv5 including the revision).
            item["event_id"] = str(uuid5(NAMESPACE_URL, f"{revision}:{item['event_id']}"))
        return item

    tracks = [
        Track.model_validate(rescope(t)) for t in json.loads((FIXTURES / "tracks.json").read_text())
    ]
    events = [
        Event.model_validate(rescope(e)) for e in json.loads((FIXTURES / "events.json").read_text())
    ]
    return tracks, events


def count(session, model, **filters):
    query = select(func.count()).select_from(model)
    for name, value in filters.items():
        query = query.where(getattr(model, name) == value)
    return session.scalar(query)


def test_saves_are_idempotent_and_round_trip(database):
    with database() as session:
        camera, video = recording(session)
        revision = uuid4()
        tracks, events = records(camera, video, revision)
        save_perception(session, tracks, events)
        save_perception(session, tracks, events)  # a replayed batch
        session.commit()
        assert count(session, TrackRecord, index_revision_id=revision) == len(tracks)
        assert count(session, EventRecord, index_revision_id=revision) == len(events)
        assert load_tracks(session, revision) == sorted(tracks, key=lambda t: t.track_id)
        assert {e.event_id for e in load_events(session, revision)} == {e.event_id for e in events}


def test_counts_by_type_and_revision_are_sql_only(database):
    with database() as session:
        camera, video = recording(session)
        first, second = uuid4(), uuid4()
        for revision in (first, second):
            save_perception(session, *records(camera, video, revision))
        session.commit()
        _, events = records(camera, video, first)
        expected = sum(1 for e in events if e.event_type == EventType.ENTRY)
        assert (
            count(session, EventRecord, index_revision_id=first, event_type=EventType.ENTRY.value)
            == expected
        )
        # Another revision of the same recording is counted separately.
        assert count(session, EventRecord, camera_id=camera.camera_id) == 2 * len(events)


def test_deleting_the_recording_removes_its_tracks_and_events(database):
    with database() as session:
        camera, video = recording(session)
        revision = uuid4()
        save_perception(session, *records(camera, video, revision))
        session.commit()
        session.delete(session.get(Video, video.video_id))
        session.commit()
        assert count(session, TrackRecord, video_id=video.video_id) == 0
        assert count(session, EventRecord, video_id=video.video_id) == 0
        assert session.get(Camera, camera.camera_id) is not None
