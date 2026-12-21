"""P06 CV stream on MPEG-1 and variable-rate originals, and the P08 stage on top of it.

A real `Walk1.mpg` (MPEG-1 in MPEG-PS) failed at perception: byte-seeking landed on the
next keyframe, and its timestamps have a 0.28 s first gap and duplicate times. These
clips reproduce both, plus a hole longer than the accepted limit.
"""

import math
import re
import subprocess
from pathlib import Path

import pytest

from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings
from recallcam_worker.preparation import (
    CV_MAX_GAP_SECONDS,
    PreparationError,
    Recording,
    describe_source,
    extract_frames,
    iter_cv_frames,
    plan_cv_batches,
    plan_preparation,
)
from recallcam_worker.stages.perception import PerceptionStage
from recallcam_worker.stages.prepare import StoredRecording
from tests.test_perception_stage import START as STAGE_START
from tests.test_perception_stage import FakeStorage, FakeWriter, RedFigureDetector, config
from tests.test_perception_stage import context as stage_context
from tests.test_preparation import (
    CAMERA,
    REVISION,
    SOURCE_REF,
    START,
    VIDEO,
    needs_ffmpeg,
    reference_raw,
)

CV_FPS = 5


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def encode(path: Path, *, mpeg: bool, retime: str | None = None, seconds: int = 12) -> Path:
    """A 25 fps testsrc2 clip; `retime` rewrites packet timestamps (no re-encoding)."""
    plain = path.with_name("plain-" + path.name)
    codec = ["-c:v", "mpeg1video", "-bf", "0", "-q:v", "4", "-f", "mpeg"] if mpeg else [
        "-c:v", "libx264", "-bf", "0", "-g", "25", "-pix_fmt", "yuv420p"]  # fmt: skip
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=25:d={seconds}",
        *codec, "-y", str(plain))  # fmt: skip
    if retime is None:
        return plain
    run("ffmpeg", "-v", "error", "-i", str(plain), "-c", "copy", "-bsf:v", f"setts=ts='{retime}'",
        *(["-f", "mpeg"] if mpeg else []), "-y", str(path))  # fmt: skip
    return path


def decoded_times(clip: Path) -> list[float]:
    """Every frame time on the recording timeline, from one full FFmpeg decode.

    The same decoder path as the stream (FFprobe's own timestamps can differ by a frame
    right after an MPEG-PS discontinuity)."""
    log = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "info", "-i", str(clip), "-map", "0:v:0",
         "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    ).stderr  # fmt: skip
    return [round(float(t), 6) for t in re.findall(r"pts_time:(-?[0-9.]+)", log)]


def close(image: bytes, reference: bytes) -> bool:
    """Same picture: MPEG-1 decodes from another keyframe can differ by one level."""
    return (
        len(image) == len(reference)
        and max(abs(a - b) for a, b in zip(image, reference, strict=True)) <= 2
    )


def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")


def stream(clip: Path, tmp_path: Path, *, batch: int = 20, **options):
    info = probe_video(clip, settings(tmp_path))
    src = describe_source(Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF), info)
    batches = plan_cv_batches(
        src,
        video_start=info.relative_video_start,
        video_end=info.video_end,
        cv_fps=CV_FPS,
        frames_per_batch=batch,
    )
    frames = [
        frame
        for item in batches
        for frame in iter_cv_frames(
            clip, src, item, settings(tmp_path), cv_fps=CV_FPS, timeout_seconds=60, **options
        )
    ]
    return frames, batches


def expected_slots(times: list[float], end: float) -> dict[int, float]:
    """The first decoded frame of each CV slot, as the stream must select it."""
    chosen: dict[int, float] = {}
    for t in times:
        slot = math.floor(t * CV_FPS + 1e-4)
        if t < end and slot not in chosen:
            chosen[slot] = t
    return chosen


@needs_ffmpeg
def test_mpeg_ps_seeks_back_far_enough_to_keep_every_slot(tmp_path):
    """Regular MPEG-1: seeking straight to a batch lost up to a keyframe interval."""
    clip = encode(tmp_path / "regular.mpg", mpeg=True)
    frames, batches = stream(clip, tmp_path)
    assert len(batches) > 1
    assert [f.reference.t for f in frames] == [pytest.approx(k / 5, abs=1e-3) for k in range(60)]
    for item in frames[::13]:  # the pictures are the right ones, not just the times
        assert close(item.image, reference_raw(clip, round(item.reference.t * 25)))


@needs_ffmpeg
def test_walk1_like_gaps_skip_empty_slots_and_keep_real_times(tmp_path):
    # MPEG-PS, 90 kHz: 0.28 s extra after the first frame and a 0.6 s hole at frame 120.
    clip = encode(tmp_path / "gaps.mpg", mpeg=True, retime="PTS+25200*gte(N,1)+54000*gte(N,120)")
    times = decoded_times(clip)
    frames, batches = stream(clip, tmp_path)
    chosen = expected_slots(times, batches[-1].t_end)
    got = {math.floor(f.reference.t * CV_FPS + 1e-4): f.reference.t for f in frames}
    assert got.keys() == chosen.keys()
    # MPEG-PS stores times on some packets only; FFmpeg interpolates the rest, so right
    # after a discontinuity a time can differ by one frame with the decode start point.
    assert all(got[s] == pytest.approx(chosen[s], abs=0.04 + 1e-3) for s in chosen)
    # The 0.2 s slot takes the 0.32 s frame (the old stream refused it as late), and the
    # 0.64 s hole after 5.04 s leaves the 5.2 s and 5.4 s slots empty.
    assert got[1] == pytest.approx(0.32, abs=1e-3)
    assert 26 not in got and 27 not in got
    assert len(chosen) < sum(b.expected for b in batches)  # some slots really are empty
    assert len({f.reference.frame_id for f in frames}) == len(frames)


@needs_ffmpeg
def test_duplicate_timestamps_give_one_frame_per_slot(tmp_path):
    # Matroska, ms: frames 51, 53, ..., 59 reuse the previous time (0.0 s / 0.08 s gaps).
    clip = encode(tmp_path / "dup.mkv", mpeg=False, retime="PTS-40*gte(N,50)*lt(N,60)*mod(N,2)")
    frames, _ = stream(clip, tmp_path)
    slots = [math.floor(f.reference.t * CV_FPS + 1e-4) for f in frames]
    assert slots == sorted(set(slots)) == list(range(60))
    assert len({f.reference.frame_id for f in frames}) == 60
    times = decoded_times(clip)
    assert any(b - a == 0 for a, b in zip(times, times[1:], strict=False))


@needs_ffmpeg
def test_a_hole_longer_than_the_limit_still_fails(tmp_path):
    # A 3 s hole at frame 100 (4 s): more than CV_MAX_GAP_SECONDS without a picture.
    clip = encode(tmp_path / "hole.mkv", mpeg=False, retime="PTS+3000*gte(N,100)")
    assert CV_MAX_GAP_SECONDS < 3
    with pytest.raises(PreparationError, match=r"No CV frame for 3\.\ds from 4\.\d+s") as error:
        stream(clip, tmp_path)
    assert str(tmp_path) not in str(error.value)
    frames, _ = stream(clip, tmp_path, max_gap_seconds=4)  # a deployment may accept more
    assert len(frames) == 60


@needs_ffmpeg
def test_stage_closes_progress_on_the_frames_actually_processed(tmp_path):
    """P10-P14 require processed == total; empty slots must not leave the stage short."""
    clip = encode(tmp_path / "gaps.mpg", mpeg=True, retime="PTS+25200*gte(N,1)+54000*gte(N,120)")
    storage, writer = FakeStorage(clip), FakeWriter(config())
    PerceptionStage(
        storage,
        lambda _: StoredRecording(STAGE_START, clip.stat().st_size),
        settings(tmp_path),
        RedFigureDetector(),
        frames_per_batch=20,
    )(stage_context(), writer)
    *_, (_, _, processed, total, unit) = writer.saved
    planned = sum(b.expected for b in stream(clip, tmp_path)[1])
    assert unit == "frames" and processed == total < planned


@needs_ffmpeg
def test_candidate_and_cv_frames_with_one_id_show_one_picture_on_mpeg_ps(tmp_path):
    """P06 JPEG candidates and P08 CV frames share frame IDs: same picture on `.mpg` too."""
    clip = encode(tmp_path / "regular.mpg", mpeg=True)
    info = probe_video(clip, settings(tmp_path))
    src = describe_source(Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF), info)
    planned = (
        plan_preparation(
            src,
            video_start=info.relative_video_start,
            video_end=info.video_end,
            chunk_seconds=10,
            overlap_seconds=2,
            keyframe_interval=2,
            frames_per_batch=2,
        )
        .batches[1]
        .frames
    )  # starts mid-file: both extractions seek
    decoded = extract_frames(
        clip,
        planned,
        src.frame_rate,
        tmp_path / "out",
        settings(tmp_path),
        timeout_seconds=60,
        image_format="png",
    )
    cv = {f.reference.frame_id: f for f in stream(clip, tmp_path)[0]}
    for item in decoded:
        frame = cv[item.planned.frame_id]
        assert frame.reference.t == pytest.approx(item.t, abs=1e-3)
        picture = run_bytes("ffmpeg", "-v", "error", "-i", str(item.path), "-f", "rawvideo",
                            "-pix_fmt", "rgb24", "pipe:1")  # fmt: skip
        assert close(frame.image, picture)


def run_bytes(*args: str) -> bytes:
    return subprocess.run(args, check=True, capture_output=True).stdout
