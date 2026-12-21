"""Command line: evaluate P08/P09 on CITIC-MTMC, then summarize several runs.

    python -m recallcam_worker.perception_eval citic --root DATA --capture 1 --camera HallWide \
        --line 24.2,8.5,30.2,8.5 --weights yolo11n.pt --output OUT
    python -m recallcam_worker.perception_eval summarize OUT/*/report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from recallcam_shared.contracts.perception import CameraConfiguration

from .citic import CameraModel, capture_outfits, load_ground_truth
from .runner import evaluation_config, run_perception
from .scoring import (
    REGIONS,
    oracle_events,
    score_colours,
    score_events,
    score_observations,
    score_selection,
    sightings,
)
from .timing import TimedDetector, performance


def _line(text: str) -> tuple[float, float, float, float]:
    values = tuple(float(v) for v in text.split(","))
    if len(values) != 4:
        raise argparse.ArgumentTypeError("Expected x1,y1,x2,y2 in map metres.")
    return values  # type: ignore[return-value]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def camera_configuration(
    model: CameraModel, line: tuple[float, float, float, float], direction: str
):
    start, end = model.project(*line[:2]), model.project(*line[2:])
    if start is None or end is None:
        raise SystemExit(f"The line {line} is not inside the {model.name} image.")
    camera_id = uuid5(NAMESPACE_URL, f"citic-mtmc/{model.name}")
    return CameraConfiguration(
        producer_version="perception-eval/0.1",
        camera_id=camera_id,
        configuration_id=uuid5(NAMESPACE_URL, f"citic-mtmc/{model.name}/{line}/{direction}"),
        version=1,
        reference_frame_id=uuid5(NAMESPACE_URL, f"citic-mtmc/{model.name}/reference"),
        lines=[
            {
                "line_id": uuid5(NAMESPACE_URL, f"citic-mtmc/{model.name}/{line}"),
                "name": "Evaluation line",
                "start": {"x": start[0], "y": start[1]},
                "end": {"x": end[0], "y": end[1]},
                "entry_direction": direction,
            }
        ],
    )


def citic(args: argparse.Namespace) -> dict:
    from ..yolo_detector import YoloDetector  # optional `perception` extra

    root = Path(args.root)
    model = CameraModel.load(root / "map_config" / f"Node{args.camera}.json")
    video = root / f"capture{args.capture}" / f"{args.camera}.mp4"
    if args.video:  # e.g. a copy without its audio track
        video = Path(args.video)
    camera = camera_configuration(model, args.line, args.entry_direction)
    config = evaluation_config(cv_model=Path(args.weights).stem, cv_fps=args.cv_fps)
    start = datetime.fromisoformat(args.start)
    output = Path(args.output)

    detector = TimedDetector(
        YoloDetector(Path(args.weights), device=args.device, image_size=args.image_size)
    )
    began = time.perf_counter()
    manifests = run_perception(
        video,
        camera,
        detector,
        output / "work",
        config=config,
        start=start,
        scale_width=args.scale_width,
    )
    seconds = time.perf_counter() - began

    tracks = [t for m in manifests for t in m["tracks"]]
    observations = [o for m in manifests for o in m["observations"]]
    events = [e for m in manifests for e in m["events"]]
    chunks = [c for m in manifests for c in m["chunks"]]
    selections = [s for m in manifests for s in m["selections"]]
    frames = sum(m["frames"] for m in manifests)
    truth = sightings(
        load_ground_truth(root / f"capture{args.capture}_gt.mot.txt"), model, cv_fps=args.cv_fps
    )
    expected = oracle_events(
        truth,
        camera,
        chunks,
        cv_fps=args.cv_fps,
        video_id=chunks[0].video_id,
        revision=chunks[0].index_revision_id,
        start=start,
    )
    people = {t.track_id for t in tracks if t.object_class.value == "person"}
    report = {
        "dataset": "citic-mtmc",
        "capture": args.capture,
        "camera": args.camera,
        "line_map": list(args.line),
        "line_image": camera.lines[0].model_dump(
            mode="json", include={"start", "end", "entry_direction"}
        ),
        "weights": {"file": Path(args.weights).name, "sha256": _sha256(Path(args.weights))},
        "cv_fps": args.cv_fps,
        "frames": frames,
        "seconds": round(seconds, 1),
        "frames_per_second": round(frames / seconds, 2) if seconds else None,
        "predicted_tracks": {
            cls: sum(1 for t in tracks if t.object_class.value == cls)
            for cls in sorted({t.object_class.value for t in tracks})
        },
        "observations": score_observations(
            truth, observations, people, aspect=model.width / model.height
        ),
        "events": score_events(expected, events, tolerance=args.tolerance),
        "selection": score_selection(chunks, selections, truth),
    }
    report["performance"] = performance(
        frames=frames,
        cv_fps=args.cv_fps,
        wall_seconds=seconds,
        detector=detector,
        settings={
            "device": args.device,
            "image_size": args.image_size,
            "scale_width": args.scale_width,
            "source_size": [model.width, model.height],
        },
    )
    report["colours"] = score_colours(
        [t for t in tracks if t.track_id in people],
        report["observations"]["track_people"],
        capture_outfits(args.capture),
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    _print(report)
    return report


def _print(report: dict) -> None:
    o, e, s = report["observations"], report["events"], report["selection"]
    speed, tracks = report["frames_per_second"], report["predicted_tracks"]
    print(
        f"capture{report['capture']} {report['camera']}: {report['frames']} frames in "
        f"{report['seconds']} s ({speed} fps), tracks {tracks}"
    )
    switches, people = o["identity_switches"], o["people"]
    print(
        f"  people: recall {o['recall']} ({o['matched']}/{o['ground_truth']}), unmatched "
        f"{o['unmatched_predicted']}, identity switches {switches}, people {people}"
    )
    for kind in ("ENTRY", "EXIT"):
        k = e[kind]
        print(
            f"  {kind}: truth {k['ground_truth']} {k['ground_truth_times']}, predicted "
            f"{k['predicted']} {k['predicted_times']}, matched {k['matched']}"
        )
    print(f"  count error {e['count_error']}")
    static, empty = s["static_share_without_annotated_people"], s["chunks_without_annotated_people"]
    print(
        f"  selection: activity recall {s['activity_recall']} of {s['annotated_activity_chunks']} "
        f"chunks, static share without annotated people {static} of {empty}, "
        f"VLM frames {s['vlm_frames']}/{s['candidate_frames']}"
    )
    if "performance" in report:
        p = report["performance"]
        print(
            f"  speed: {p['real_time_factor']}x real time ({p['frames_per_second']} fps), "
            f"detector {p['detector_ms_per_frame']} ms/frame ({p['detector_share']:.0%}), "
            f"other {p['other_ms_per_frame']} ms/frame, peak RSS {p['peak_memory_mib']} MiB, "
            f"image_size {p['image_size']}, "
            f"scale_width {p['scale_width']}"
        )
    if "colours" in report:  # reports written before the colour score have none
        c = report["colours"]
        for region in REGIONS:
            r = c[region]
            print(
                f"  {region} colour: accuracy {r['accuracy']} ({r['correct']}/{r['named']}), "
                f"coverage {r['coverage']} of {r['evaluated']} tracks, confusion {r['confusion']}"
            )


def summarize(args: argparse.Namespace) -> dict:
    reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.reports]
    total = {"runs": len(reports), "frames": 0, "seconds": 0.0}
    sums = dict.fromkeys(
        ["truth", "matched_obs", "truth_events", "predicted_events", "matched_events",
         "moving", "covered", "empty", "empty_static", "vlm", "candidates", "switches"],
        0,
    )  # fmt: skip
    for r in reports:
        o, e, s = r["observations"], r["events"], r["selection"]
        total["frames"] += r["frames"]
        total["seconds"] += r["seconds"]
        sums["truth"] += o["ground_truth"]
        sums["matched_obs"] += o["matched"]
        sums["switches"] += o["identity_switches"]
        for kind in ("ENTRY", "EXIT"):
            sums["truth_events"] += e[kind]["ground_truth"]
            sums["predicted_events"] += e[kind]["predicted"]
            sums["matched_events"] += e[kind]["matched"]
        moving = s["annotated_activity_chunks"]
        sums["moving"] += moving
        sums["covered"] += round((s["activity_recall"] or 0) * moving)
        empty = s["chunks_without_annotated_people"]
        sums["empty"] += empty
        sums["empty_static"] += round((s["static_share_without_annotated_people"] or 0) * empty)
        sums["vlm"] += s["vlm_frames"]
        sums["candidates"] += s["candidate_frames"]
        _print(r)
    t = sums["truth_events"]
    colours = _colour_totals([r["colours"] for r in reports if "colours" in r])
    speed = _speed_totals([r["performance"] for r in reports if "performance" in r])
    summary = {
        **total,
        "seconds": round(total["seconds"], 1),
        "person_recall": round(sums["matched_obs"] / sums["truth"], 4) if sums["truth"] else None,
        "identity_switches": sums["switches"],
        "entry_exit_truth": t,
        "entry_exit_predicted": sums["predicted_events"],
        "entry_exit_matched": sums["matched_events"],
        "count_error": round(abs(sums["predicted_events"] - t) / t, 4) if t else None,
        "activity_recall": round(sums["covered"] / sums["moving"], 4) if sums["moving"] else None,
        "static_share_without_annotated_people": (
            round(sums["empty_static"] / sums["empty"], 4) if sums["empty"] else None
        ),
        "vlm_frames": sums["vlm"],
        "candidate_frames": sums["candidates"],
        **({"colours": colours} if colours else {}),
        **({"performance": speed} if speed else {}),
    }
    print(json.dumps(summary, indent=2))
    return summary


def _speed_totals(runs: list[dict]) -> dict:
    if not runs:
        return {}
    video = sum(r["video_seconds"] for r in runs)
    wall = sum(r["wall_seconds"] for r in runs)
    detector = sum(r["detector_seconds"] for r in runs)
    frames = sum(r["frames"] for r in runs)
    peaks = [r["peak_memory_mib"] for r in runs]
    return {
        "runs": len(runs),
        "frames": frames,
        "video_seconds": round(video, 1),
        "wall_seconds": round(wall, 1),
        "real_time_factor": round(video / wall, 2) if wall else None,
        "frames_per_second": round(frames / wall, 2) if wall else None,
        "detector_share": round(detector / wall, 3) if wall else None,
        "real_time_factor_range": [
            min(r["real_time_factor"] for r in runs),
            max(r["real_time_factor"] for r in runs),
        ],
        "peak_process_mib": max(peaks),
    }


def _colour_totals(scores: list[dict]) -> dict:
    if not scores:
        return {}
    totals = {}
    for region in REGIONS:
        rows = [row for c in scores for row in c["tracks"]]
        named = [row for row in rows if row[region] is not None]
        correct = sum(c[region]["correct"] for c in scores)
        confusion: dict[str, dict[str, int]] = {}
        for c in scores:
            for accepted, found in c[region]["confusion"].items():
                for colour, n in found.items():
                    bucket = confusion.setdefault(accepted, {})
                    bucket[colour] = bucket.get(colour, 0) + n
        totals[region] = {
            "evaluated": len(rows),
            "named": len(named),
            "coverage": round(len(named) / len(rows), 4) if rows else None,
            "correct": correct,
            "accuracy": round(correct / len(named), 4) if named else None,
            "confusion": confusion,
        }
    totals["runs"] = len(scores)
    return totals


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m recallcam_worker.perception_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("citic", help="Evaluate one CITIC-MTMC capture and camera.")
    run.add_argument("--root", required=True, help="Extracted CITIC-MTMC release.")
    run.add_argument("--capture", type=int, required=True, choices=[1, 2, 3])
    run.add_argument("--camera", required=True, help="Node name, e.g. HallWide, PC, PF.")
    run.add_argument("--line", type=_line, required=True, help="x1,y1,x2,y2 in map metres.")
    run.add_argument(
        "--entry-direction",
        default="positive_to_negative",
        choices=["positive_to_negative", "negative_to_positive"],
    )
    run.add_argument(
        "--video", help="Use this file instead of capture<N>/<camera>.mp4 (e.g. audio removed)."
    )
    run.add_argument("--weights", required=True)
    run.add_argument("--device", default="cpu")
    run.add_argument("--image-size", type=int, default=640, help="YOLO inference size.")
    run.add_argument(
        "--scale-width", type=int, help="Deliver CV frames at this width (default: original)."
    )
    run.add_argument("--cv-fps", type=float, default=5.0)
    run.add_argument("--tolerance", type=float, default=2.0, help="Event time tolerance (s).")
    run.add_argument("--start", default="2021-10-06T20:00:00+00:00")
    run.add_argument("--output", required=True)
    run.set_defaults(handler=citic)
    summary = commands.add_parser("summarize", help="Combine report.json files.")
    summary.add_argument("reports", nargs="+")
    summary.set_defaults(handler=summarize)
    args = parser.parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
