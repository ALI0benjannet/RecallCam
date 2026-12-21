"""Each P06 FFmpeg batch stops reading at the end of its span.

`-t` after `-i` is an output limit. The select filters emit nothing after the span, so that
limit never triggered and every batch decoded the rest of the original: on a 173 s
1080p CITIC video the CV stream took 47.7 s in 150-frame batches against 14.8 s in one.
As an input option the demuxer stops after the span (19.3 s, 21 Dec 2026).
"""

import subprocess

import pytest

from recallcam_worker.preparation import extract_frames, iter_cv_frames, plan_cv_batches
from tests.test_preparation import (
    clip_source,
    make_clip,
    needs_ffmpeg,
    plan,
    settings,
)


def input_duration(command: list[str]) -> float:
    """The `-t` given before `-i`, or fail: an output `-t` would not bound decoding."""
    before_input = command[: command.index("-i")]
    assert "-t" in before_input, "the batch duration must be an input option"
    assert "-t" not in command[command.index("-i") :]
    return float(before_input[before_input.index("-t") + 1])


@needs_ffmpeg
def test_cv_batches_bound_the_input_they_decode(tmp_path, monkeypatch):
    clip = make_clip(tmp_path / "clip.mp4", seconds=12)
    src = clip_source(clip, tmp_path)
    batch = plan_cv_batches(src, video_start=0, cv_fps=5, frames_per_batch=10)[2]  # 4-6 s
    commands = []
    real = subprocess.Popen

    def spy(command, *args, **kwargs):
        commands.append(command)
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy)
    frames = list(iter_cv_frames(clip, src, batch, settings(tmp_path), cv_fps=5,
                                 timeout_seconds=60))  # fmt: skip
    assert len(frames) == 10
    seek = float(commands[0][commands[0].index("-ss") + 1])
    assert seek == pytest.approx(3.0)  # 1 s before the batch
    assert seek + input_duration(commands[0]) == pytest.approx(6.08, abs=1e-6)  # + 2 periods


@needs_ffmpeg
def test_candidate_frame_batches_bound_the_input_they_decode(tmp_path, monkeypatch):
    clip = make_clip(tmp_path / "clip.mp4", seconds=12)
    src = clip_source(clip, tmp_path)
    frames = plan(src, batch=2).batches[1].frames
    commands = []
    real = subprocess.run

    def spy(command, *args, **kwargs):
        commands.append(command)
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    decoded = extract_frames(clip, frames, src.frame_rate, tmp_path / "out",
                             settings(tmp_path), timeout_seconds=60)  # fmt: skip
    assert [d.planned for d in decoded] == list(frames)
    seek = float(commands[0][commands[0].index("-ss") + 1])
    assert seek + input_duration(commands[0]) == pytest.approx(
        frames[-1].target + 2 / src.frame_rate, abs=1e-6
    )
