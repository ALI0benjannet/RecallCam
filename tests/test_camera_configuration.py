"""P07 camera line/zone rules, P01 compatibility and job snapshot capture."""

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr, ValidationError

from recallcam_backend.services import indexing_jobs
from recallcam_shared.contracts.camera_configuration import (
    CameraConfigurationCreate,
    crossing,
    line_side,
    point_in_zone,
    reference_frame_id,
)
from recallcam_shared.contracts.perception import CameraConfiguration, CameraLine, CameraZone, Point
from recallcam_shared.settings import Settings

FIXTURE = Path(__file__).parent / "contracts" / "fixtures" / "camera_configuration.json"


def point(x, y):
    return Point(x=x, y=y)


def door(**overrides):
    values = {
        "line_id": uuid4(),
        "name": "Main door",
        "start": point(0.1, 0.5),
        "end": point(0.9, 0.5),
        "entry_direction": "negative_to_positive",
    }
    return CameraLine(**{**values, **overrides})


def lobby(**overrides):
    corners = [point(0.2, 0.2), point(0.6, 0.2), point(0.6, 0.6), point(0.2, 0.6)]
    values = {"zone_id": uuid4(), "name": "Lobby", "polygon": corners}
    return CameraZone(**{**values, **overrides})


def payload(**overrides):
    values = {
        "base_version": 0,
        "reference_video_id": uuid4(),
        "lines": [door()],
        "zones": [lobby()],
    }
    return CameraConfigurationCreate(**{**values, **overrides})


def test_side_convention_uses_screen_coordinates_with_y_downward():
    # Walking left to right along a horizontal line, the lower half of the image is positive.
    start, end = point(0.1, 0.5), point(0.9, 0.5)
    assert line_side(start, end, point(0.5, 0.9)) == "positive"
    assert line_side(start, end, point(0.5, 0.1)) == "negative"
    assert line_side(start, end, point(0.5, 0.5)) is None
    assert line_side(end, start, point(0.5, 0.9)) == "negative"


def test_crossing_follows_entry_direction_and_ignores_passing_beside_the_segment():
    line = door()
    assert crossing(line, point(0.5, 0.3), point(0.5, 0.7)) == "entry"
    assert crossing(line, point(0.5, 0.7), point(0.5, 0.3)) == "exit"
    reversed_line = door(entry_direction="positive_to_negative")
    assert crossing(reversed_line, point(0.5, 0.3), point(0.5, 0.7)) == "exit"
    # Beyond the segment's end, or staying on one side, is not a crossing.
    assert crossing(line, point(0.95, 0.3), point(0.95, 0.7)) is None
    assert crossing(line, point(0.5, 0.3), point(0.6, 0.4)) is None


def test_point_in_zone():
    assert point_in_zone(lobby(), point(0.4, 0.4))
    assert not point_in_zone(lobby(), point(0.8, 0.4))


def test_editor_rejects_short_lines_crossing_zones_and_duplicates():
    with pytest.raises(ValidationError, match="too short"):
        payload(lines=[door(end=point(0.105, 0.5))])
    # Asymmetric so P01 accepts its area; only the editor rule rejects the crossing edges.
    bow_tie = [point(0.2, 0.2), point(0.8, 0.7), point(0.6, 0.2), point(0.2, 0.6)]
    with pytest.raises(ValidationError, match="cross"):
        payload(zones=[lobby(polygon=bow_tie)])
    sliver = [point(0.1, 0.1), point(0.2, 0.2), point(0.3, 0.30001)]
    with pytest.raises(ValidationError, match="too small"):
        payload(zones=[lobby(polygon=sliver)])
    with pytest.raises(ValidationError, match="unique name"):
        payload(zones=[lobby(name="main DOOR")])
    shared = uuid4()
    with pytest.raises(ValidationError, match="identifier"):
        payload(lines=[door(line_id=shared)], zones=[lobby(zone_id=shared)])
    with pytest.raises(ValidationError):
        point(1.2, 0.5)
    assert payload(note="  ").note is None


def test_reference_frame_id_is_stable_per_recording():
    video = UUID("33333333-3333-4333-8333-333333333333")
    assert reference_frame_id(video) == reference_frame_id(video)
    assert reference_frame_id(video) != reference_frame_id(uuid4())


def test_snapshot_captures_p01_record_and_changes_revision():
    settings = Settings(_env_file=None, vlm_api_key=SecretStr("private-key"))
    record = CameraConfiguration.model_validate(json.loads(FIXTURE.read_text()))
    bare_revision, bare = indexing_jobs.configuration_snapshot(settings)
    revision, snapshot = indexing_jobs.configuration_snapshot(settings, record)
    assert "camera configuration revision" in bare["pending"]
    assert "camera configuration revision" not in snapshot["pending"]
    assert not snapshot["execution_ready"]
    # P03 admission validates exactly this key as the P01 record.
    assert CameraConfiguration.model_validate(snapshot["camera_configuration"]) == record
    assert revision != bare_revision
    edited = record.model_copy(update={"version": 2, "configuration_id": uuid4()})
    assert indexing_jobs.configuration_snapshot(settings, edited)[0] != revision
    assert "private-key" not in repr(snapshot)
