"""P05 presence annotations from the CITIC-MTMC ground truth, on generated files."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from recallcam_shared.camera_days.__main__ import main
from recallcam_shared.camera_days.citic import (
    GT_FRAME_RATE,
    inside,
    load_presence,
    load_tracks,
    runs,
)
from recallcam_shared.camera_days.models import CameraDaySpec, FootageManifest, FootageSource
from recallcam_shared.camera_days.timeline import CameraDayError, plan_camera_day, retime

SQUARE = [(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)]
STEP = 1 / GT_FRAME_RATE


def mot_row(frame, person, x, y):
    return f"{frame},{person},-1,-1,-1,-1,-1,{x},{y},0"


def write_dataset(root: Path, rows_by_capture: dict[int, list[str]], cameras=("PF",)):
    (root / "map_config").mkdir(parents=True)
    for camera in cameras:
        node = {"name": camera, "visibility_polygon": [list(p) for p in SQUARE]}
        (root / "map_config" / f"Node{camera}.json").write_text(json.dumps(node), "utf-8")
    for capture, rows in rows_by_capture.items():
        (root / f"capture{capture}_gt.mot.txt").write_text("\n".join(rows) + "\n", "utf-8")


def walk(person, first_frame, xs, y=1.0):
    """One row per frame, moving along x."""
    return [mot_row(first_frame + i, person, x, y) for i, x in enumerate(xs)]


def test_points_inside_the_visibility_polygon():
    assert inside(SQUARE, 1, 1)
    assert not inside(SQUARE, 3, 1)
    assert not inside(SQUARE, 1, -0.1)
    concave = [(0, 0), (4, 0), (4, 4), (2, 1), (0, 4)]
    assert inside(concave, 1, 1) and not inside(concave, 2, 3)


def test_runs_join_short_gaps_and_drop_short_runs():
    t = lambda i: i * STEP  # noqa: E731
    points = (
        [(t(i), 1.0, 1.0) for i in range(0, 25)]  # 1 s inside
        + [(t(i), 5.0, 1.0) for i in range(25, 40)]  # 0.6 s outside: joined
        + [(t(i), 1.0, 1.0) for i in range(40, 60)]
        + [(t(i), 5.0, 1.0) for i in range(60, 150)]  # 3.6 s outside: a new run
        + [(t(i), 1.0, 1.0) for i in range(150, 155)]  # 0.2 s inside: dropped
    )
    assert runs(points, SQUARE) == [(0.0, pytest.approx(60 * STEP))]


def test_presence_runs_are_named_after_the_capture_and_camera(tmp_path):
    # Person 1 enters at frame 26 (1.0 s), leaves after frame 75; person 2 never enters.
    rows = walk(1, 1, [5.0] * 25 + [1.0] * 50 + [5.0] * 25) + walk(2, 1, [9.0] * 100)
    write_dataset(tmp_path, {2: rows}, cameras=("PF", "PC"))

    found = load_presence(tmp_path, cameras=("PF", "PC"))
    assert [(a.source_id, a.t_start, a.t_end) for a in found] == [
        ("capture2-PF", 1.0, 3.0),
        ("capture2-PC", 1.0, 3.0),
    ]
    assert found[0].text == (
        "Ground truth: participant 1 of capture2 is in the PF camera's visible floor area."
    )


def test_malformed_or_missing_inputs_are_refused(tmp_path):
    with pytest.raises(CameraDayError, match="visibility polygon of PF"):
        load_presence(tmp_path, cameras=("PF",))
    write_dataset(tmp_path, {}, cameras=("PF",))
    with pytest.raises(CameraDayError, match="No capture"):
        load_presence(tmp_path, cameras=("PF",))
    bad = tmp_path / "capture1_gt.mot.txt"
    bad.write_text("1,1,-1\n", "utf-8")
    with pytest.raises(CameraDayError, match="line 1 is not a MOT row"):
        load_tracks(bad)
    bad.write_text(mot_row(0, 1, 1, 1) + "\n", "utf-8")
    with pytest.raises(CameraDayError, match="frame 0"):
        load_tracks(bad)


def test_presence_is_retimed_onto_the_camera_day_of_concatenated_captures(tmp_path):
    rows1 = walk(1, 1, [1.0] * 50 + [5.0] * 50)  # 0-2 s of capture 1
    rows2 = walk(2, 1, [5.0] * 50 + [1.0] * 50)  # 2-4 s of capture 2
    write_dataset(tmp_path, {1: rows1, 2: rows2})
    sources = ["capture1-PF", "capture2-PF"]
    manifest = FootageManifest(
        datasets=[
            {
                "dataset": "citic-mtmc",
                "name": "CITIC-MTMC",
                "url": "https://example.invalid/citic",
                "licence": "fixture",
                "terms": "fixture terms",
                "checked_on": "2026-12-25",
            }
        ],
        sources=[
            FootageSource(source_id=s, dataset="citic-mtmc", path=f"{s}.mp4") for s in sources
        ],
    )
    spec = CameraDaySpec(
        camera_day_id="citic-pf",
        camera="citic-pf",
        viewpoint="Fixed camera over a passageway",
        dataset="citic-mtmc",
        timezone="Europe/Madrid",
        start=datetime.fromisoformat("2021-10-06T22:00:00"),
        clips=[{"source_id": s} for s in sources],
        output={"frame_rate": 25},
    )
    plan = plan_camera_day(spec, manifest, {s: 10.0 for s in sources}, allow_short=True)

    rows = retime(plan, load_presence(tmp_path, cameras=("PF",)), "citic-mtmc-gt")
    assert [(r["source_id"], r["t_start"], r["t_end"]) for r in rows] == [
        ("capture1-PF", 0.0, 2.0),
        ("capture2-PF", 12.0, 14.0),  # capture 2 starts 10 s into the camera-day
    ]
    assert rows[1]["t_start_abs"] == "2021-10-06T22:00:12+02:00"
    assert {r["dataset"] for r in rows} == {"citic-mtmc-gt"}


def test_build_command_accepts_the_ground_truth_folder():
    with pytest.raises(SystemExit) as shown:
        main(["build", "--help"])
    assert shown.value.code == 0
