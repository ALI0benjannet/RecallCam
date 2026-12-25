"""Encode a camera-day from local footage with FFmpeg and write its records.

Each clip is normalized (rate, size, pixel format) to exactly the planned number of
frames, then the segments are concatenated without re-encoding. Output videos stay
local: the dataset terms forbid redistributing UCF-Crime footage.
"""

import hashlib
import json
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path

from recallcam_shared.camera_days.citic import DATASET as CITIC_DATASET
from recallcam_shared.camera_days.models import FootageManifest, OutputFormat
from recallcam_shared.camera_days.timeline import (
    TOOL_VERSION,
    CameraDayError,
    CameraDayPlan,
    PlannedClip,
    SourceAnnotation,
    load_uca,
    retime,
    survqa_entry,
)
from recallcam_shared.media import InvalidMedia, MediaToolUnavailable, probe_video
from recallcam_shared.settings import Settings

ENCODE_TIMEOUT_SECONDS = 4 * 3600


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024**2):
            digest.update(block)
    return digest.hexdigest()


def resolve(footage_root: Path, relative: str) -> Path:
    root = footage_root.resolve()
    path = (root / relative).resolve()
    if root not in path.parents:
        raise CameraDayError("A footage path escapes the footage root.")
    return path


def probe_sources(
    manifest: FootageManifest,
    source_ids: Iterable[str],
    footage_root: Path,
    settings: Settings,
    *,
    verify_checksums: bool = True,
) -> dict[str, float]:
    """Durations of the local source files, after checking their recorded SHA-256."""
    durations = {}
    for source_id in source_ids:
        source = manifest.source(source_id)
        path = resolve(footage_root, source.path)
        if not path.is_file():
            raise CameraDayError(f"{source_id} is missing under the footage root.")
        if verify_checksums and source.sha256 and sha256_file(path) != source.sha256:
            raise CameraDayError(f"{source_id} does not match its recorded SHA-256.")
        try:
            durations[source_id] = probe_video(path, settings).duration
        except (InvalidMedia, MediaToolUnavailable) as error:
            raise CameraDayError(f"{source_id} cannot be read: {error}") from error
    return durations


def _run(command: list[str], what: str) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            command, capture_output=True, timeout=ENCODE_TIMEOUT_SECONDS, check=False
        )
    except FileNotFoundError as error:
        raise CameraDayError("FFmpeg/FFprobe is unavailable.") from error
    except subprocess.TimeoutExpired as error:
        raise CameraDayError(f"{what} exceeded its time limit.") from error
    if result.returncode != 0:
        raise CameraDayError(f"{what} failed in FFmpeg.")
    return result


def count_frames(path: Path, settings: Settings) -> int:
    result = _run(
        [
            settings.ffprobe_binary,
            "-v",
            "error",
            "-count_packets",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(path),
        ],
        "Frame counting",
    )
    return int(result.stdout.decode().strip().split(",")[0])


def encode_segment(
    original: Path, clip: PlannedClip, output: OutputFormat, destination: Path, settings: Settings
) -> None:
    fps, w, h = output.frame_rate, output.width, output.height
    _run(
        [
            settings.ffmpeg_binary,
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-ss",
            f"{clip.t_in:.6f}",
            "-i",
            str(original),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            (
                f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
            ),
            "-frames:v",
            str(clip.frames),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(output.crf),
            "-g",
            str(2 * fps),
            "-threads",
            "1",  # fixed thread count keeps x264 output reproducible
            "-video_track_timescale",
            str(fps * 1000),
            "-fflags",
            "+bitexact",
            "-flags:v",
            "+bitexact",
            "-map_metadata",
            "-1",
            "-y",
            str(destination),
        ],
        f"Encoding {clip.source.source_id}",
    )
    frames = count_frames(destination, settings)
    if frames != clip.frames:
        raise CameraDayError(
            f"{clip.source.source_id} produced {frames} of {clip.frames} frames; "
            "the source is shorter or damaged."
        )


def build_camera_day(
    plan: CameraDayPlan,
    manifest: FootageManifest,
    footage_root: Path,
    output_root: Path,
    settings: Settings,
    *,
    uca: dict | None = None,
    presence: list[SourceAnnotation] | None = None,
) -> Path:
    """Write <output>/<id>/<id>.mp4, timeline.json, annotations.jsonl and survqa.json."""
    folder = output_root / plan.spec.camera_day_id
    folder.mkdir(parents=True, exist_ok=True)
    video = folder / f"{plan.spec.camera_day_id}.mp4"
    with tempfile.TemporaryDirectory(dir=folder, prefix=".segments-") as scratch:
        segments = []
        for clip in plan.clips:
            segment = Path(scratch) / f"{clip.index:04d}.mp4"
            encode_segment(
                resolve(footage_root, clip.source.path), clip, plan.spec.output, segment, settings
            )
            segments.append(segment)
        listing = Path(scratch) / "segments.txt"
        listing.write_text("".join(f"file '{s.name}'\n" for s in segments), encoding="utf-8")
        _run(
            [
                settings.ffmpeg_binary,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(listing),
                "-c",
                "copy",
                "-fflags",
                "+bitexact",
                "-map_metadata",
                "-1",
                "-movflags",
                "+faststart",
                "-y",
                str(video),
            ],
            "Concatenation",
        )
    frames = count_frames(video, settings)
    duration = probe_video(video, settings).duration
    if frames != plan.frames or abs(duration - plan.duration) > 1 / plan.spec.output.frame_rate:
        raise CameraDayError(
            f"The camera-day has {frames} frames / {duration:.3f} s; "
            f"planned {plan.frames} / {plan.duration:.3f} s."
        )

    annotations = []
    if uca is not None:
        annotations = retime(plan, load_uca(uca), "uca")  # only clips in this plan
    if presence is not None:  # CITIC-MTMC ground truth, see citic.py
        annotations += retime(plan, presence, CITIC_DATASET)
        annotations.sort(key=lambda a: (a["t_start"], a["t_end"], a["source_id"], a["text"]))
    timeline = {
        "tool_version": TOOL_VERSION,
        "fingerprint": plan.fingerprint(),
        "camera_day_id": plan.spec.camera_day_id,
        "camera": plan.spec.camera,
        "camera_id": str(plan.camera_id),
        "video_id": str(plan.video_id),
        "viewpoint": plan.spec.viewpoint,
        "dataset": plan.spec.dataset,
        "terms": manifest.terms(plan.spec.dataset).model_dump(mode="json"),
        "simulated_timeline": True,
        "timezone": plan.spec.timezone,
        "start_abs": plan.absolute(0).isoformat(),
        "end_abs": plan.absolute(plan.duration).isoformat(),
        "duration_seconds": plan.duration,
        "frames": plan.frames,
        "output": plan.spec.output.model_dump(mode="json"),
        "video": {"file": video.name, "sha256": sha256_file(video)},
        "clips": [
            {
                "index": c.index,
                "source_id": c.source.source_id,
                "source_sha256": c.source.sha256,
                "t_in": c.t_in,
                "t_out": c.t_out,
                "frames": c.frames,
                "target_start": c.target_start,
                "target_end": c.target_end,
            }
            for c in plan.clips
        ],
        "mappings": [m.model_dump(mode="json") for m in plan.mappings()],
        "annotation_count": len(annotations),
    }
    (folder / "timeline.json").write_text(
        json.dumps(timeline, indent=2, sort_keys=True), encoding="utf-8"
    )
    (folder / "annotations.jsonl").write_text(
        "".join(json.dumps(a, sort_keys=True, ensure_ascii=False) + "\n" for a in annotations),
        encoding="utf-8",
    )
    (folder / "survqa.json").write_text(json.dumps(survqa_entry(plan), indent=2), encoding="utf-8")
    return folder
