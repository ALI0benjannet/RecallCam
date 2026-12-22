"""P17 perception measurements for evaluation runs: detector time and peak memory.

P17 attempt records cover the worker process only, without FFmpeg children, and measure
committed progress rather than where the time goes. These helpers split one evaluation
run into detector time and the rest (decoding, tracking, colours, P09 events/selection
and manifests), and read the peak resident memory of the Python process. Linux reports
`ru_maxrss` in KiB. FFmpeg's own memory is not reported: children are forked from this
process, so their `RUSAGE_CHILDREN` peak repeats the parent's size (measured: identical
values), which would be misleading.
"""

from __future__ import annotations

import os
import resource
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass

from ..perception import Detector, RawDetection
from ..preparation import CVFrame


@dataclass
class TimedDetector:
    """Wraps a `Detector` and accumulates the wall time spent inside `detect`."""

    detector: Detector
    seconds: float = 0.0
    calls: int = 0
    frames: int = 0

    def detect(self, frames: Sequence[CVFrame]) -> list[list[RawDetection]]:
        began = time.perf_counter()
        try:
            return self.detector.detect(frames)
        finally:
            self.seconds += time.perf_counter() - began
            self.calls += 1
            self.frames += len(frames)


def peak_memory_mib() -> float:
    """Peak RSS of this Python process (model, frames, tracker), in MiB."""
    scale = 1 / 1024 if sys.platform != "darwin" else 1 / (1024 * 1024)  # KiB vs bytes
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale, 1)


def performance(
    *,
    frames: int,
    cv_fps: float,
    wall_seconds: float,
    detector: TimedDetector,
    settings: dict,
) -> dict:
    """Speed and memory of one run; `real_time_factor` is video seconds per wall second."""
    video_seconds = frames / cv_fps
    other = max(0.0, wall_seconds - detector.seconds)
    torch_threads = None
    if "torch" in sys.modules:
        torch_threads = sys.modules["torch"].get_num_threads()
    return {
        **settings,
        "frames": frames,
        "video_seconds": round(video_seconds, 1),
        "wall_seconds": round(wall_seconds, 1),
        "frames_per_second": round(frames / wall_seconds, 2) if wall_seconds else None,
        "real_time_factor": round(video_seconds / wall_seconds, 2) if wall_seconds else None,
        "detector_seconds": round(detector.seconds, 1),
        "detector_share": round(detector.seconds / wall_seconds, 3) if wall_seconds else None,
        "detector_ms_per_frame": (
            round(1000 * detector.seconds / detector.frames, 1) if detector.frames else None
        ),
        "other_ms_per_frame": round(1000 * other / frames, 1) if frames else None,
        "peak_memory_mib": peak_memory_mib(),
        "cpus_visible": os.cpu_count(),
        "torch_threads": torch_threads,
    }
