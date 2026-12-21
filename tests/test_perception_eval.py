"""P08/P09 evaluation tools: CITIC-MTMC parsing, projection, oracle events and scores.

A synthetic calibrated camera looks straight down at the floor: map point (x, y) appears at
normalized image position (0.5 + 0.1 x, 0.5 + 0.1 y). A person walks across a line at
x = 0 and back, so the expected entry and exit are known exactly.
"""

import argparse
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from test_perception_stage import CAMERA_CONFIGURATION, RedFigureDetector, make_clip, needs_ffmpeg
from test_selection import REVISION, SCOPE, START, VIDEO, chunks

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import BoundingBox, Track
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_worker.perception_eval.__main__ import (
    _speed_totals,
    camera_configuration,
    main,
    summarize,
)
from recallcam_worker.perception_eval.citic import (
    CAPTURE_OUTFITS,
    CameraModel,
    GroundTruthPoint,
    capture_outfits,
    load_ground_truth,
    point_in_polygon,
)
from recallcam_worker.perception_eval.runner import evaluation_config, run_perception
from recallcam_worker.perception_eval.scoring import (
    Sighting,
    oracle_events,
    score_colours,
    score_events,
    score_observations,
    score_selection,
    sightings,
)
from recallcam_worker.perception_eval.timing import TimedDetector, performance

NODE = {
    "name": "Overhead",
    "image": {"width": 100, "height": 100},
    "calibration": {
        "distortion": False,
        "intr_mtx": [[100, 0, 50], [0, 100, 50], [0, 0, 1]],
        "R_t_mat": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 10]],
    },
    "visibility_polygon": [[-4, -4], [4, -4], [4, 4], [-4, 4]],
}
LINE = (0.0, -3.0, 0.0, 3.0)  # map metres; drawn top to bottom in the image


@pytest.fixture
def model(tmp_path):
    path = tmp_path / "NodeOverhead.json"
    path.write_text(json.dumps(NODE))
    return CameraModel.load(path)


def walk() -> list[GroundTruthPoint]:
    """Person 1 at 25 FPS: x from -3.5 to 3.5 m over 0-7 s at y = 0, then back by 14 s."""
    points = []
    for frame in range(0, 351):
        t = frame / 25
        x = -3.5 + t if t <= 7 else 3.5 - (t - 7)
        points.append(GroundTruthPoint(frame, 1, x, 0.0))
    return points


def test_ground_truth_file_is_parsed_and_sorted(tmp_path):
    path = tmp_path / "gt.mot.txt"
    path.write_text("60,2,-1,-1,-1,-1,-1,28.5,9.4,0\n59,1,-1,-1,-1,-1,-1,25.2,12.6,0\n\n")
    assert load_ground_truth(path) == [
        GroundTruthPoint(59, 1, 25.2, 12.6),
        GroundTruthPoint(60, 2, 28.5, 9.4),
    ]
    assert load_ground_truth(path)[0].t == pytest.approx(2.36)
    path.write_text("60,2,-1,-1\n")
    with pytest.raises(ValueError, match=":1: expected a MOT15 row"):
        load_ground_truth(path)


def test_polygon_and_projection(model, tmp_path):
    square = [(0, 0), (2, 0), (2, 2), (0, 2)]
    assert point_in_polygon(1, 1, square) and not point_in_polygon(3, 1, square)
    assert model.project(0, 0) == pytest.approx((0.5, 0.5))
    assert model.project(4, -2) == pytest.approx((0.9, 0.3))
    assert model.project(6, 0) is None  # outside the image
    assert model.sees(4.5, 0) is None  # in the image but outside the visible floor
    behind = {
        **NODE,
        "calibration": {
            **NODE["calibration"],
            "R_t_mat": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, -10]],
        },
    }
    path = tmp_path / "NodeBehind.json"
    path.write_text(json.dumps(behind))
    assert CameraModel.load(path).project(0, 0) is None
    path.write_text(
        json.dumps({**NODE, "calibration": {"homography": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}})
    )
    with pytest.raises(ValueError, match="no full calibration"):
        CameraModel.load(path)


def test_sightings_follow_the_cv_grid_and_the_visible_floor(model):
    points = [GroundTruthPoint(f, 1, 0.0, 0.0) for f in (0, 3, 5, 10)]
    points.append(GroundTruthPoint(15, 1, 4.5, 0.0))  # outside the visible floor
    assert sightings(points, model, cv_fps=5) == [
        Sighting(0.0, 1, 0.5, 0.5),
        Sighting(0.2, 1, 0.5, 0.5),
        Sighting(0.4, 1, 0.5, 0.5),
    ]


def test_line_outside_the_image_is_refused(model):
    with pytest.raises(SystemExit, match="not inside the Overhead image"):
        camera_configuration(model, (0, -6, 0, 6), "positive_to_negative")


def truth_events(model):
    camera = camera_configuration(model, LINE, "positive_to_negative")
    truth = sightings(walk(), model, cv_fps=5)
    events = oracle_events(
        truth, camera, chunks(15), cv_fps=5, video_id=VIDEO, revision=REVISION, start=START
    )
    return camera, truth, events


def test_oracle_events_use_the_p09_line_rules(model):
    camera, truth, events = truth_events(model)
    line = camera.lines[0]
    assert (line.start.x, line.start.y, line.end.x, line.end.y) == pytest.approx(
        (0.5, 0.2, 0.5, 0.8)
    )
    # Moving right goes from the positive to the negative side: entry, then exit on the way back.
    assert [e.event_type for e in events] == [EventType.ENTRY, EventType.EXIT]
    # x = 0 at 3.5 s and 10.5 s; hysteresis (0.01 = 0.1 m) adds about one CV frame.
    assert 3.5 <= events[0].t <= 3.8 and 10.5 <= events[1].t <= 10.8
    assert all(e.line_id == line.line_id for e in events)


def observation(t, track, x, y):
    return TrackObservation(
        producer_version="p08-test",
        **SCOPE,
        frame_id=uuid4(),
        detection_id=uuid4(),
        track_id=track,
        t=t,
        t_abs=START + timedelta(seconds=t),
        bbox=BoundingBox(x=x - 0.02, y=y - 0.1, width=0.04, height=0.1),
    )


def test_observations_are_matched_per_frame_with_identity_switches():
    truth = [Sighting(k / 5, 1, 0.2 + 0.01 * k, 0.6) for k in range(10)]
    predicted = [observation(s.t, 7 if s.t < 1 else 8, s.x + 0.01, s.y) for s in truth[1:]]
    predicted.append(observation(0.4, 9, 0.9, 0.9))  # far from anyone: unmatched
    predicted.append(observation(0.6, 50, 0.4, 0.6))  # not a person track: ignored
    score = score_observations(truth, predicted, {7, 8, 9}, aspect=16 / 9)
    assert score["ground_truth"] == 10 and score["matched"] == 9 and score["recall"] == 0.9
    assert score["predicted"] == 10 and score["unmatched_predicted"] == 1
    assert score["identity_switches"] == 1
    assert score["people"]["1"] == {
        "sightings": 10,
        "matched": 9,
        "tracks": 2,
        "identity_switches": 1,
    }
    assert score["mean_distance"] == pytest.approx(0.01 * 16 / 9, abs=1e-4)
    assert score["track_people"] == {"7": {"1": 4}, "8": {"1": 5}}  # 9 matched nobody


def track(track_id: int, upper: str | None, lower: str | None) -> Track:
    attributes = {}
    for region, colour in (("upper", upper), ("lower", lower)):
        if colour is not None:
            attributes |= {f"{region}_colour": colour, f"{region}_colour_confidence": 0.7}
    return Track.model_validate(
        {
            "producer_version": "test", **SCOPE,
            "track_id": track_id, "class": "person",
            "confidence": 0.9, "t_start": 0, "t_end": 1, "t_start_abs": START,
            "t_end_abs": START + timedelta(seconds=1), "attributes": attributes,
        }
    )  # fmt: skip


def test_colours_are_scored_per_track_against_the_person_it_followed():
    outfits = capture_outfits(1)  # person 1 all black, person 2 print T-shirt and jeans
    tracks = [
        track(1, "black", "grey"),  # person 1: upper right, black trousers read as grey
        track(2, "grey", "blue"),  # person 2: both right (charcoal T-shirt may read grey)
        track(3, None, "black"),  # person 2: no upper colour, jeans read as black
        track(4, "red", "red"),  # a 3-frame fragment: counted apart
    ]
    people = {"1": {"1": 40}, "2": {"2": 30, "1": 2}, "3": {"2": 10}, "4": {"1": 3}}
    score = score_colours(tracks, people, outfits)
    assert score["short_tracks"] == 1
    assert [(r["track"], r["person"], r["frames"]) for r in score["tracks"]] == [
        (1, 1, 40), (2, 2, 30), (3, 2, 10)]  # fmt: skip
    upper, lower = score["upper"], score["lower"]
    assert (upper["evaluated"], upper["named"], upper["correct"]) == (3, 2, 2)
    assert upper["coverage"] == pytest.approx(2 / 3, abs=1e-4) and upper["accuracy"] == 1.0
    assert (lower["named"], lower["correct"], lower["accuracy"]) == (
        3,
        1,
        pytest.approx(1 / 3, abs=1e-4),
    )
    assert lower["frame_weighted_accuracy"] == pytest.approx(30 / 80)
    assert lower["confusion"] == {"black": {"grey": 1}, "blue": {"blue": 1, "black": 1}}


def test_capture_three_swaps_the_clothing_of_the_ground_truth_ids():
    assert CAPTURE_OUTFITS[1] == CAPTURE_OUTFITS[2] == {1: "all-black", 2: "print-and-jeans"}
    assert capture_outfits(3)[1] == capture_outfits(1)[2]
    assert capture_outfits(3)[2]["lower"] == frozenset({"black"})


def test_events_are_counted_and_matched_in_time(model):
    _, _, truth = truth_events(model)
    entry, exit_ = truth
    predicted = [
        entry.model_copy(update={"t": entry.t + 1.5}),  # matched within 2 s
        entry.model_copy(update={"t": 12.0}),  # extra entry
        exit_.model_copy(update={"t": exit_.t + 2.5}),  # too late to match
    ]
    score = score_events(truth, predicted, tolerance=2.0)
    assert score["ENTRY"]["ground_truth"] == 1 and score["ENTRY"]["predicted"] == 2
    assert score["ENTRY"]["matched"] == 1 and score["ENTRY"]["extra"] == 1
    assert score["ENTRY"]["time_offsets"] == [1.5]
    assert score["EXIT"]["matched"] == 0 and score["EXIT"]["missed"] == 1
    assert score["count_error"] == 0.5  # 3 predicted for 2 true crossings
    assert score_events([], [])["count_error"] is None


def selection(chunk, status, vlm):
    frames = chunk.candidate_frame_ids
    return FrameSelection(
        producer_version="p09-test",
        **SCOPE,
        chunk_id=chunk.chunk_id,
        activity_status=status,
        activity_reasons=["motion"] if status == "active" else [],
        visual_frame_ids=frames if status == "active" else frames[:1],
        vlm_frame_ids=frames[:vlm],
        caption_skip_reason=None if status == "active" else "unchanged_scene",
    )


def test_selection_scores_annotated_activity_and_empty_chunks():
    plan = chunks(26)  # [0,10) [8,18) [16,26) [24,26)
    truth = [Sighting(k / 5, 1, 0.1 + 0.02 * k, 0.5) for k in range(0, 40)]  # moving, 0-8 s
    truth += [Sighting(19 + k / 5, 2, 0.5, 0.5) for k in range(0, 10)]  # standing, 19-21 s
    chosen = [
        selection(plan[0], "active", 3),
        selection(plan[1], "static", 0),
        selection(plan[2], "static", 0),
        selection(plan[3], "active", 1),
    ]
    score = score_selection(plan, chosen, truth)
    assert [r["annotated"] for r in score["rows"]] == ["moving", "none", "present", "none"]
    assert score["annotated_activity_chunks"] == 1 and score["activity_recall"] == 1.0
    assert score["chunks_without_annotated_people"] == 2
    assert score["static_share_without_annotated_people"] == 0.5
    assert score["vlm_frames"] == 4 and score["candidate_frames"] == 16


def test_summarize_combines_reports(tmp_path):
    def report(truth, predicted, matched, recall):
        return {
            "capture": 1, "camera": "HallWide", "frames": 100, "seconds": 10.0,
            "frames_per_second": 10.0, "predicted_tracks": {"person": 1},
            "observations": {"ground_truth": 10, "matched": round(10 * recall), "recall": recall,
                             "unmatched_predicted": 0, "identity_switches": 1, "people": {}},
            "events": {
                "ENTRY": {"ground_truth": truth, "predicted": predicted, "matched": matched,
                          "ground_truth_times": [], "predicted_times": []},
                "EXIT": {"ground_truth": 0, "predicted": 0, "matched": 0,
                         "ground_truth_times": [], "predicted_times": []},
                "count_error": None,
            },
            "selection": {"annotated_activity_chunks": 2, "activity_recall": 0.5,
                          "chunks_without_annotated_people": 4,
                          "static_share_without_annotated_people": 0.75,
                          "vlm_frames": 5, "candidate_frames": 20},
        }  # fmt: skip

    paths = []
    for index, values in enumerate([(4, 5, 4, 1.0), (6, 5, 5, 0.8)]):
        path = tmp_path / f"r{index}.json"
        path.write_text(json.dumps(report(*values)))
        paths.append(str(path))
    summary = summarize(argparse.Namespace(reports=paths))
    assert main(["summarize", *paths]) == 0  # the command line runs the same function
    assert summary["entry_exit_truth"] == 10 and summary["entry_exit_predicted"] == 10
    assert summary["entry_exit_matched"] == 9 and summary["count_error"] == 0.0
    assert summary["person_recall"] == 0.9 and summary["identity_switches"] == 2
    assert summary["activity_recall"] == 0.5
    assert summary["static_share_without_annotated_people"] == 0.75
    assert "colours" not in summary  # reports from before the colour score


def test_summarize_adds_up_colour_scores(tmp_path):
    score = score_colours(
        [track(1, "black", "grey"), track(2, "black", "blue")],
        {"1": {"1": 20}, "2": {"2": 20}},
        capture_outfits(1),
    )
    base = {
        "capture": 1, "camera": "HallWide", "frames": 10, "seconds": 1.0,
        "frames_per_second": 10.0, "predicted_tracks": {},
        "observations": {"ground_truth": 1, "matched": 1, "recall": 1.0,
                         "unmatched_predicted": 0, "identity_switches": 0, "people": {}},
        "events": {k: {"ground_truth": 0, "predicted": 0, "matched": 0,
                       "ground_truth_times": [], "predicted_times": []} for k in ("ENTRY", "EXIT")}
        | {"count_error": None},
        "selection": {"annotated_activity_chunks": 0, "activity_recall": None,
                      "chunks_without_annotated_people": 0,
                      "static_share_without_annotated_people": None,
                      "vlm_frames": 0, "candidate_frames": 0},
        "colours": score,
    }  # fmt: skip
    paths = []
    for index in range(2):
        path = tmp_path / f"r{index}.json"
        path.write_text(json.dumps(base))
        paths.append(str(path))
    colours = summarize(argparse.Namespace(reports=paths))["colours"]
    assert colours["runs"] == 2
    assert (colours["upper"]["named"], colours["upper"]["correct"]) == (4, 4)
    assert (colours["lower"]["named"], colours["lower"]["correct"]) == (4, 2)
    assert colours["lower"]["confusion"] == {"black": {"grey": 2}, "blue": {"blue": 2}}


@needs_ffmpeg
def test_runner_runs_the_real_stage_on_a_local_file(tmp_path):
    (tmp_path / "capture1").mkdir()
    clip = make_clip(tmp_path / "capture1" / "clip.mp4")
    manifests = run_perception(
        clip,
        CAMERA_CONFIGURATION,
        RedFigureDetector(),
        tmp_path / "work",
        config=evaluation_config(cv_model="red-figure"),
        start=START,
        frames_per_batch=12,
    )
    assert sum(m["frames"] for m in manifests) == 40
    tracks = [t for m in manifests for t in m["tracks"]]
    events = [e for m in manifests for e in m["events"]]
    chunks_ = [c for m in manifests for c in m["chunks"]]
    assert len(tracks) == 1 and [e.event_type for e in events] == [EventType.ENTRY]
    # Production chunking: 10 s every 8 s, so the 8 s clip is one chunk of 8 s.
    assert [(c.t_start, c.t_end, c.boundary_status) for c in chunks_] == [(0, 8, "final")]


@needs_ffmpeg
def test_timed_run_splits_detector_time_and_reads_peak_memory(tmp_path):
    (tmp_path / "capture1").mkdir()
    clip = make_clip(tmp_path / "capture1" / "clip.mp4")
    detector = TimedDetector(RedFigureDetector())
    manifests = run_perception(
        clip,
        CAMERA_CONFIGURATION,
        detector,
        tmp_path / "work",
        config=evaluation_config(cv_model="red-figure"),
        start=START,
        frames_per_batch=12,
        scale_width=64,  # delivered smaller; boxes stay normalized to the original
    )
    frames = sum(m["frames"] for m in manifests)
    assert detector.frames == frames == 40 and detector.calls >= 4
    report = performance(
        frames=frames, cv_fps=5, wall_seconds=4.0, detector=detector, settings={"scale_width": 64}
    )
    assert report["scale_width"] == 64 and report["video_seconds"] == 8.0
    assert report["real_time_factor"] == 2.0 and report["frames_per_second"] == 10.0
    assert 0 <= report["detector_share"] <= 1
    assert report["peak_memory_mib"] > 10


def test_summarize_adds_up_speed(tmp_path):
    def run(video, wall, detector, rss):
        return {"frames": int(video * 5), "video_seconds": video, "wall_seconds": wall,
                "detector_seconds": detector, "real_time_factor": round(video / wall, 2),
                "peak_memory_mib": rss}  # fmt: skip

    assert _speed_totals([run(100, 50, 25, 900), run(60, 20, 5, 950)]) == {
        "runs": 2, "frames": 800, "video_seconds": 160, "wall_seconds": 70,
        "real_time_factor": 2.29, "frames_per_second": 11.43, "detector_share": 0.429,
        "real_time_factor_range": [2.0, 3.0], "peak_process_mib": 950,
    }  # fmt: skip
    assert _speed_totals([]) == {}
