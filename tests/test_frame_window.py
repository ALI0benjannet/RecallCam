"""P06 candidate frames and CV stream share one rule for late starts and small holes.

A MEVID G419 original (H.264 with B-frames in AVI, no presentation times) failed P06
preparation with "Decoded 62 of 64 candidate frames": its first decoded picture is at
0.067 s, outside a one-frame window at 0 s, and seeking to 0 dropped every picture before
the second keyframe (2.067 s), so the 2 s target was empty too. The AVI here reproduces
both. Holes are made by dropping frames while keeping their timestamps.
"""

import subprocess
from pathlib import Path

import pytest

from recallcam_shared.media import probe_video
from recallcam_worker.preparation import (
    PreparationError,
    Recording,
    describe_source,
    extract_frames,
    frame_window,
    plan_preparation,
)
from tests.test_cv_stream_irregular import decoded_times, stream
from tests.test_preparation import (
    CAMERA,
    REVISION,
    SOURCE_REF,
    START,
    VIDEO,
    needs_ffmpeg,
    settings,
)

CV_FPS = 5  # as in tests.test_cv_stream_irregular
WINDOW = frame_window(CV_FPS, 2)


def run(*args: str) -> None:
    subprocess.run(args, check=True, capture_output=True)


def late_start_avi(path: Path) -> Path:
    """30 fps H.264 with B-frames in AVI: the first picture decodes at 2/30 s."""
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:d=8",
        "-c:v", "libx264", "-bf", "3", "-g", "60", "-pix_fmt", "yuv420p", "-f", "avi",
        "-y", str(path))  # fmt: skip
    return path


def with_hole(path: Path, start: float, end: float, *, seconds: int = 12) -> Path:
    """25 fps clip without the frames in [start, end); the others keep their times."""
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=25:d={seconds}",
        "-vf", f"select='not(between(t,{start},{end - 1e-3}))'", "-fps_mode", "passthrough",
        "-c:v", "libx264", "-bf", "0", "-g", "25", "-pix_fmt", "yuv420p",
        "-y", str(path))  # fmt: skip
    return path


def candidates(clip: Path, tmp_path: Path, **options):
    info = probe_video(clip, settings(tmp_path))
    src = describe_source(Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF), info)
    plan = plan_preparation(
        src,
        video_start=info.relative_video_start,
        video_end=info.video_end,
        chunk_seconds=10,
        overlap_seconds=2,
        keyframe_interval=2,
        frames_per_batch=64,
    )
    frames = plan.batches[0].frames
    out = tmp_path / f"out-{len(list(tmp_path.glob('out-*')))}"
    return frames, extract_frames(
        clip, frames, src.frame_rate, out, settings(tmp_path), timeout_seconds=60, **options
    )


def test_frame_window_is_one_cv_slot_capped_at_the_interval():
    assert frame_window(5, 2) == pytest.approx(0.2)
    assert frame_window(10, 2) == pytest.approx(0.1)
    assert frame_window(5, 0.1) == pytest.approx(0.1)
    with pytest.raises(PreparationError):
        frame_window(0, 2)


@needs_ffmpeg
def test_late_first_frame_and_start_seek_on_avi(tmp_path):
    clip = late_start_avi(tmp_path / "late.avi")
    first = decoded_times(clip)[0]
    assert first == pytest.approx(2 / 30, abs=1e-3)

    frames, decoded = candidates(clip, tmp_path, window_seconds=WINDOW)
    assert [d.planned.target for d in decoded] == [f.target for f in frames]
    assert decoded[0].t == pytest.approx(first, abs=1e-3)  # real time, target 0 s
    assert decoded[1].t == pytest.approx(2.0, abs=1e-3)  # lost to the 0 s seek before

    cv = {f.reference.frame_id: f.reference.t for f in stream(clip, tmp_path)[0]}
    assert min(cv.values()) == pytest.approx(first, abs=1e-3)
    for item in decoded:  # same rule, same picture: one ID and one time
        assert cv[item.planned.frame_id] == pytest.approx(item.t, abs=1e-3)


@needs_ffmpeg
def test_one_frame_window_skips_the_late_start_instead_of_failing(tmp_path):
    clip = late_start_avi(tmp_path / "late.avi")
    frames, decoded = candidates(clip, tmp_path)  # window: one source frame
    assert [d.planned.target for d in decoded] == [f.target for f in frames[1:]]


@needs_ffmpeg
def test_hole_wider_than_the_window_skips_one_candidate(tmp_path):
    clip = with_hole(tmp_path / "hole.mp4", 3.96, 4.32)
    frames, decoded = candidates(clip, tmp_path, window_seconds=WINDOW)
    targets = [d.planned.target for d in decoded]
    assert 4.0 not in targets
    assert targets == [f.target for f in frames if f.target != 4.0]
    for item in decoded:
        assert item.planned.target <= item.t < item.planned.target + WINDOW
    # The CV stream skips the same slots and keeps going.
    cv = {round(f.reference.t, 3) for f in stream(clip, tmp_path)[0]}
    assert not any(3.96 <= t < 4.32 for t in cv)


@needs_ffmpeg
def test_hole_over_the_gap_limit_fails(tmp_path):
    clip = with_hole(tmp_path / "long.mp4", 3.96, 6.32)
    with pytest.raises(PreparationError, match=r"Decoded \d+ of \d+ candidate frames; no frame"):
        candidates(clip, tmp_path, window_seconds=WINDOW)


@needs_ffmpeg
def test_overlapping_windows_are_rejected(tmp_path):
    clip = with_hole(tmp_path / "plain.mp4", 100, 101, seconds=4)
    with pytest.raises(PreparationError, match="not overlap"):
        candidates(clip, tmp_path, window_seconds=2.5)
