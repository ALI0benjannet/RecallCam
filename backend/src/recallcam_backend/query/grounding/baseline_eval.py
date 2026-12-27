"""R06 measurements for R16: run the baseline on local videos with UCA-style annotations.

    python -m recallcam_backend.query.grounding.baseline_eval \\
        --uca "UCF Annotation/json/UCFCrime_Test.json" --videos data/footage/ucf-crime \\
        --out data/evaluation/r06-uca-test.json [--limit 50] [--revision <commit>]

Protocol (UCA temporal sentence grounding): each source video is one window, each
sentence one query with its annotated span. Frames are decoded once per video at the
baseline rate and encoded once, then reused for all of its sentences. The report holds
R1@0.3/0.5/0.7, mIoU and mAP (shared R06/R07 metrics), latency, and an error analysis
by span length and by failure kind.

With `--survqa` instead of `--uca`, the queries are the SurvQA development questions
answered by moments (Q1, Q4) on one camera-day, and `--videos` holds the camera-day
videos (<camera-day id>.mp4). Without `--padding` the windows are whole days: raise
`--max-window` above the day's length. These are pilot figures on unreviewed labels.

Needs FFmpeg and the `embeddings` runtime (worker image). Footage and reports stay under
the git-ignored data/ folder.
"""

import argparse
import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from recallcam_backend.query.grounding.baseline import (
    BaselineGrounder,
    BaselineParams,
    FrameSample,
    GroundingInputError,
)
from recallcam_backend.query.grounding.metrics import GroundingExample, Prediction, evaluate, iou
from recallcam_backend.query.grounding.trained import GroundingRequest
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.media import MEDIA_DEMUXERS

_PTS = re.compile(r"\bpts_time:([-+0-9.eE]+)")
ZERO = UUID(int=0)
LENGTH_BUCKETS = ((0, 5, "<5s"), (5, 15, "5-15s"), (15, 1e9, ">=15s"))


class ImageEncoder(Protocol):
    embedding_space: str

    def encode_images(self, images: Sequence[Path]) -> list[list[float]]: ...


def sample_frames(
    video: Path, start: float, end: float, fps: float, folder: Path, ffmpeg: str = "ffmpeg"
) -> list[tuple[float, Path]]:
    """First decoded frame of each 1/fps slot in [start, end), with its recording time."""
    if end <= start or fps <= 0:
        raise GroundingInputError("Sampling needs a positive span and rate.")
    pattern = folder / "frame_%06d.jpg"
    select = f"isnan(prev_selected_t)+gt(floor(t*{fps}+1e-6),floor(prev_selected_t*{fps}+1e-6))"
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-v", "info",
        "-protocol_whitelist", "file", "-format_whitelist", MEDIA_DEMUXERS,
        "-ss", f"{start:.6f}", "-t", f"{end - start:.6f}", "-i", str(video),
        "-an", "-vf", f"select='{select}',showinfo", "-fps_mode", "passthrough",
        "-q:v", "3", str(pattern),
    ]  # fmt: skip
    result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise GroundingInputError("FFmpeg could not decode the window.")
    times = [start + float(match) for match in _PTS.findall(result.stderr)]
    paths = sorted(folder.glob("frame_*.jpg"))
    if len(times) != len(paths) or not paths:
        raise GroundingInputError(f"Decoded {len(paths)} frames but timed {len(times)}.")
    return list(zip(times, paths, strict=True))


@dataclass
class LocalVideoSamples:
    """`FrameSamples` over one local video; each window is decoded and encoded once."""

    video: Path
    encoder: ImageEncoder
    ffmpeg: str = "ffmpeg"
    batch_size: int = 32
    _cache: dict = field(default_factory=dict)

    @property
    def embedding_space(self) -> str:
        return self.encoder.embedding_space

    def samples(self, request: GroundingRequest, fps: float) -> list[FrameSample]:
        key = (request.window.t_start, request.window.t_end, fps)
        if key not in self._cache:
            with tempfile.TemporaryDirectory(prefix="r06-frames-") as folder:
                frames = sample_frames(
                    self.video, request.window.t_start, request.window.t_end, fps,
                    Path(folder), self.ffmpeg,
                )  # fmt: skip
                vectors: list[list[float]] = []
                for i in range(0, len(frames), self.batch_size):
                    vectors += self.encoder.encode_images(
                        [p for _, p in frames[i : i + self.batch_size]]
                    )
            self._cache[key] = [
                FrameSample(t, v) for (t, _), v in zip(frames, vectors, strict=True)
            ]
        return self._cache[key]


@dataclass(frozen=True)
class Query:
    query_id: str
    video: str
    text: str
    duration: float
    spans: tuple[tuple[float, float], ...]


def load_uca(path: Path) -> list[Query]:
    """UCA JSON: {video: {duration, timestamps: [[s, e], ...], sentences: [...]}}."""
    data = json.loads(path.read_text(encoding="utf-8"))
    queries = []
    for video, item in sorted(data.items()):
        for i, (span, text) in enumerate(zip(item["timestamps"], item["sentences"], strict=True)):
            start, end = float(span[0]), float(span[1])
            if end > start and text.strip():
                queries.append(
                    Query(
                        f"{video}#{i}",
                        video,
                        text.strip(),
                        float(item["duration"]),
                        ((start, end),),
                    )
                )
    return queries


SURVQA_MOMENT_TYPES = ("Q1", "Q4")  # questions answered by moments of one video


def survqa_queries(items: Sequence[dict[str, Any]]) -> list[Query]:
    """Exported SurvQA items as grounding queries on their camera-day video.

    Keeps answerable Q1 (one moment) and Q4 (all the moments) questions on a single
    camera-day: the video is the camera-day, named by its id, and the evidence
    intervals become spans in seconds from the start of the day.
    """
    queries = []
    for item in items:
        if (
            item["type"] not in SURVQA_MOMENT_TYPES
            or not item["answerable"]
            or len(item["camera_days"]) != 1
            or not item["evidence"]
        ):
            continue
        start = datetime.fromisoformat(item["period"]["start"])
        end = datetime.fromisoformat(item["period"]["end"])
        spans = tuple(
            sorted(
                (
                    (datetime.fromisoformat(span["start"]) - start).total_seconds(),
                    (datetime.fromisoformat(span["end"]) - start).total_seconds(),
                )
                for span in item["evidence"]
            )
        )
        queries.append(
            Query(
                item["id"],
                item["camera_days"][0],
                item["question"].strip(),
                (end - start).total_seconds(),
                spans,
            )
        )
    return queries


def _window(query: Query, padding: float | None) -> TimeRange:
    """Whole video, or the annotated spans padded on each side like R05 `grounding_window`."""
    start, end = 0.0, query.duration
    if padding is not None:
        first, last = query.spans[0][0], max(span[1] for span in query.spans)
        start, end = max(0.0, first - padding), min(query.duration, last + padding)
    origin = datetime(2000, 1, 1, tzinfo=UTC)
    return TimeRange(
        t_start=start,
        t_end=end,
        t_start_abs=origin + timedelta(seconds=start),
        t_end_abs=origin + timedelta(seconds=end),
    )


def _bucket(span: tuple[float, float]) -> str:
    length = span[1] - span[0]
    return next(name for low, high, name in LENGTH_BUCKETS if low <= length < high)


def _failure(top: tuple[float, float, float] | None, truth: tuple[float, float]) -> str:
    if top is None:
        return "abstained"
    overlap = iou(top[:2], truth)
    if overlap >= 0.5:
        return "hit"
    if overlap == 0:
        return "wrong_place"
    if top[1] - top[0] > 2 * (truth[1] - truth[0]):
        return "too_long"
    if top[1] - top[0] < 0.5 * (truth[1] - truth[0]):
        return "too_short"
    return "shifted"


def run(
    queries: Sequence[Query],
    video_path: Callable[[str], Path | None],
    grounder_for: Callable[[Path], BaselineGrounder],
    max_window: float,
    padding: float | None = None,
) -> dict[str, Any]:
    """Whole-video windows by default; with `padding`, oracle windows around each span."""
    rows, examples, skipped = [], [], {"missing_video": 0, "window_too_long": 0}
    by_video: dict[str, list[Query]] = {}
    for query in queries:
        by_video.setdefault(query.video, []).append(query)
    latencies = []
    for video, items in by_video.items():
        path = video_path(video)
        if path is None:
            skipped["missing_video"] += len(items)
            continue
        grounder = grounder_for(path)
        for query in items:
            window = _window(query, padding)
            if window.t_end - window.t_start > max_window:
                skipped["window_too_long"] += 1
                continue
            request = GroundingRequest(query.text, ZERO, ZERO, ZERO, window)
            began = time.perf_counter()
            predicted = grounder.predict(query.text, request)
            latencies.append(time.perf_counter() - began)
            examples.append(
                GroundingExample(
                    query.query_id, [Prediction(s, e, c) for s, e, c in predicted], query.spans
                )
            )
            top = predicted[0] if predicted else None
            # With several spans (SurvQA Q4), the top moment is read against its best match.
            truth = max(query.spans, key=lambda span: iou(top[:2], span)) if top else query.spans[0]
            rows.append(
                {
                    "query_id": query.query_id,
                    "query": query.text,
                    "truth": truth,
                    "spans": len(query.spans),
                    "top": top,
                    "iou": iou(top[:2], truth) if top else 0.0,
                    "bucket": _bucket(truth),
                    "outcome": _failure(top, truth),
                    "seconds": round(latencies[-1], 3),
                }
            )
    report: dict[str, Any] = {"skipped": skipped, "queries": rows}
    if examples:
        report["metrics"] = evaluate(examples)
        report["latency_seconds"] = {
            "mean": statistics.fmean(latencies),
            "max": max(latencies),
            "note": "first query of a video includes decoding and encoding its frames",
        }
        report["by_length"] = {
            name: {
                "n": len(group),
                "R1@0.5": 100 * sum(r["iou"] >= 0.5 for r in group) / len(group),
                "mIoU": 100 * statistics.fmean(r["iou"] for r in group),
            }
            for _, _, name in LENGTH_BUCKETS
            if (group := [r for r in rows if r["bucket"] == name])
        }
        outcomes: dict[str, int] = {}
        for row in rows:
            outcomes[row["outcome"]] = outcomes.get(row["outcome"], 0) + 1
        report["outcomes"] = outcomes
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--uca", type=Path, help="UCA JSON annotations")
    source.add_argument(
        "--survqa",
        action="store_true",
        help="SurvQA development questions (Q1/Q4, one camera-day each)",
    )
    parser.add_argument("--videos", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0, help="first N queries (0: all)")
    parser.add_argument("--model", default="google/siglip-base-patch16-256-multilingual")
    parser.add_argument("--revision", default="main", help="pin a Hugging Face commit")
    parser.add_argument("--space", default="siglip-base-256-multilingual")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--fps", type=float, default=1.0)
    parser.add_argument("--smoothing", type=float, default=3.0)
    parser.add_argument("--threshold", type=float, default=0.6)
    parser.add_argument("--min-peak", type=float, default=0.0)
    parser.add_argument("--max-window", type=float, default=300.0)
    parser.add_argument(
        "--padding",
        type=float,
        default=None,
        help="seconds around each span (default: whole video)",
    )
    args = parser.parse_args(argv)

    from recallcam_shared.contracts.processing_config import ModelSettings
    from recallcam_shared.embeddings.siglip import SigLIPEncoder

    encoder = SigLIPEncoder(
        ModelSettings(
            model_id=args.model, model_version=args.revision,
            embedding_space=args.space, dimensions=768,
        ),
        device=args.device,
    )  # fmt: skip
    params = BaselineParams(
        fps=args.fps,
        smoothing_seconds=args.smoothing,
        relative_threshold=args.threshold,
        min_peak=args.min_peak,
        max_window_seconds=args.max_window,
    )
    if args.survqa:
        from recallcam_backend.query.evaluation.survqa import benchmark
        from recallcam_backend.query.evaluation.survqa.__main__ import ROOT
        from recallcam_backend.query.evaluation.survqa.records import load

        data = load(ROOT)
        if data.problems:
            print("SurvQA has problems: run `survqa check` first.", file=sys.stderr)
            return 1
        queries = survqa_queries(benchmark.export_items(data, "development", unreviewed=True))
        annotations = "SurvQA development questions (unreviewed included)"
    else:
        queries = load_uca(args.uca)
        annotations = args.uca.name
    if args.limit:
        queries = queries[: args.limit]

    def video_path(name: str) -> Path | None:
        matches = sorted(args.videos.rglob(f"{name}.mp4"))
        return matches[0] if matches else None

    grounder_version = BaselineGrounder(
        encoder, LocalVideoSamples(Path(), encoder), params
    ).model_version
    report = run(
        queries,
        video_path,
        lambda path: BaselineGrounder(encoder, LocalVideoSamples(path, encoder), params),
        args.max_window,
        args.padding,
    )
    report["setup"] = {
        "model": args.model,
        "revision": args.revision,
        "params": asdict(params),
        "model_version": grounder_version,
        "annotations": annotations,
        "windows": "whole video" if args.padding is None else f"span ± {args.padding:g} s",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report.get(k) for k in ("metrics", "skipped", "outcomes")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
