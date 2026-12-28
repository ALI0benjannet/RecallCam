"""P16 camera-day archive. Synthetic rows in an isolated migrated PostgreSQL database."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Response

from recallcam_backend.routes import videos
from recallcam_backend.services.camera_archive import camera_days
from recallcam_shared.contracts.access import Permission, Role
from recallcam_shared.database.models import Camera, Video


def test_archive_route_precedes_recording_lookup_and_requires_footage_read():
    paths = [route.path for route in videos.router.routes]
    assert paths.index("/videos/archive") < paths.index("/videos/{video_id}")
    route = videos.router.routes[paths.index("/videos/archive")]
    assert route.endpoint.__recallcam_permission__ == Permission.FOOTAGE_READ


def test_archive_groups_before_paging_and_preserves_local_days(database):
    with database() as session:
        name = f"Archive-{uuid4()}"
        camera = Camera(name=name, timezone="UTC")
        session.add(camera)
        session.flush()

        def add(start, state="ready", filename=None):
            row = Video(
                camera_id=camera.camera_id,
                title="Renamed footage",
                original_filename=filename or f"sim-{uuid4().hex}-00001.mp4",
                content_type="video/mp4",
                expected_byte_size=123,
                byte_size=123,
                sha256="c" * 64,
                source_bucket="test",
                object_key=f"videos/{uuid4()}/original.mp4",
                recording_start=start,
                recording_end=start + timedelta(minutes=2),
                recording_timezone="America/New_York",
                upload_state=state,
                metadata_state="ready",
                duration_seconds=120,
            )
            session.add(row)
            return row

        # The clock moves forward on March 8. The camera's current timezone is unrelated.
        midnight = datetime(2026, 3, 8, 5, tzinfo=UTC)
        previous = add(midnight - timedelta(minutes=2))
        spanning = add(midnight - timedelta(minutes=1))
        following = add(midnight + timedelta(minutes=1))
        failed = add(midnight, state="failed")
        manual = add(midnight, filename="sim-manual.mp4")
        hall = add(midnight, filename="hall.mp4")
        session.flush()
        newest = camera_days(session, name, None, 1, 1)
        assert newest.total == 2 and len(newest.items) == 1
        today = newest.items[0]
        assert today.start == midnight and today.end - today.start == timedelta(hours=23)
        assert [c.video_id for c in today.clips] == [spanning.video_id, following.video_id]
        assert today.clips[0].start < today.start
        assert today.clips[1].indexing_status == "not_indexed"
        yesterday = camera_days(session, name, None, 2, 1).items[0]
        assert yesterday.end == midnight and yesterday.day == date(2026, 3, 7)
        assert [c.video_id for c in yesterday.clips] == [previous.video_id, spanning.video_id]
        assert camera_days(session, name, today.day, 1, 6).items == [today]
        assert camera_days(session, name + "%", None, 1, 6).total == 0

        def library(role, **filters):
            page = videos.list_videos(
                request=None,
                response=Response(),
                current=SimpleNamespace(role=role),
                session=session,
                search=name,
                page=1,
                page_size=20,
                **filters,
            )
            return {item.video_id for item in page.items}

        manual_ids = {manual.video_id, hall.video_id}
        assert library(Role.OPERATOR, include_camera_clips=False) == manual_ids
        assert library(Role.ADMINISTRATOR, include_camera_clips=False) == manual_ids | {
            failed.video_id
        }
        assert library(Role.OPERATOR) == manual_ids | {
            previous.video_id,
            spanning.video_id,
            following.video_id,
        }
