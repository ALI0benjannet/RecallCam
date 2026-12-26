"""P06 video preparation: original timeline, provisional chunks and candidate frames.

The plan is a pure function of the probed original and the job's processing settings,
so a resumed job recomputes identical chunk and frame identifiers. Frames are decoded
from the original in bounded batches with FFmpeg; no model inference happens here.
Final chunk boundaries are agreed later with P09 activity selection.
"""

import math
import queue
import re
import subprocess
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.media import MEDIA_DEMUXERS, MediaInfo
from recallcam_shared.settings import Settings

PRODUCER = "p06-prepare/0.1"
FRAME_NAMESPACE = uuid5(NAMESPACE_URL, "recallcam:p06:frame")
# Float tolerance for grid arithmetic; far below one frame period at any real rate.
EPSILON = 1e-6
# Seek this far before a CV batch, as candidate extraction does: MPEG-PS (`.mpg`) and other
# byte-seeking demuxers can otherwise land on the next keyframe and lose the batch start.
CV_SEEK_MARGIN_SECONDS = 1.0
# Longest run without a decoded frame that the CV stream accepts. Variable-rate and MPEG-1
# originals have short holes; a longer run means a damaged or truncated original.
CV_MAX_GAP_SECONDS = 2.0
# Order and time frames by presentation timestamps. After a seek, MPEG-PS decode times put
# each picture one frame late (the 5.20 s slot showed the 5.16 s picture). Candidate and
# CV frames share frame IDs, so both extractions use the same flag.
PRESENTATION_TIMES = ("-fflags", "+igndts")
MAX_DIAGNOSTIC_BYTES = 4 * 1024**2


def frame_window(cv_fps: float, keyframe_interval: float) -> float:
    """Length of the window in which a target takes its frame, for both extractions.

    A target's frame is the first decoded frame in [target, target + window). The window is
    one CV slot, so a candidate frame and the CV frame at the same instant are the same
    picture with the same ID. It is capped at the keyframe interval so that candidate
    windows never overlap. A late first frame (an AVI without presentation times starts at
    0.067 s) or a small hole then still gives a frame, with its real decoded time.
    """
    if cv_fps <= 0 or keyframe_interval <= 0:
        raise PreparationError("The CV rate and the keyframe interval must be positive.")
    return min(1 / cv_fps, keyframe_interval)


def _seek(seek: float) -> list[str]:
    # No `-ss` at the start: on an AVI without presentation times, seeking to 0 dropped
    # every picture before the second keyframe (MEVID G419 restarted at 2.067 s).
    return ["-ss", f"{seek:.6f}"] if seek > 0 else []


class PreparationError(ValueError):
    """Safe message: the original or the settings cannot produce a valid timeline."""


@dataclass(frozen=True)
class Recording:
    video_id: UUID
    camera_id: UUID
    index_revision_id: UUID
    recording_start: datetime
    source: StorageReference


@dataclass(frozen=True)
class PlannedFrame:
    grid_index: int
    target: float  # recording-relative seconds; the decoded frame starts at or just after it
    frame_id: UUID


@dataclass(frozen=True)
class PlannedBatch:
    index: int
    frames: tuple[PlannedFrame, ...]
    chunks: tuple[Chunk, ...]  # chunks whose last candidate frame belongs to this batch
    frames_done: int  # cumulative frames after this batch


@dataclass(frozen=True)
class PreparationPlan:
    source: VideoSource
    video_start: float
    frames: tuple[PlannedFrame, ...]
    chunks: tuple[Chunk, ...]
    batches: tuple[PlannedBatch, ...]


def describe_source(recording: Recording, info: MediaInfo) -> VideoSource:
    if info.frame_rate is None:
        raise PreparationError("The original has no usable frame rate; it cannot be sampled.")
    return VideoSource(
        producer_version=PRODUCER,
        video_id=recording.video_id,
        camera_id=recording.camera_id,
        index_revision_id=recording.index_revision_id,
        recording_start=recording.recording_start,
        duration_seconds=info.duration,
        width=info.width,
        height=info.height,
        frame_rate=info.frame_rate,
        source=recording.source,
    )


def frame_id(source: VideoSource, target: float) -> UUID:
    """Identity of "the first decoded frame at or after `target`" in this revision.

    Keyed by the target instant, so the candidate-frame grid and the CV sampling grid
    give the same ID to the same source frame whenever their targets coincide.
    """
    key = f"{source.index_revision_id}/{source.video_id}/{round(target * 1_000_000)}"
    return uuid5(FRAME_NAMESPACE, key)


def _multiple(value: float, of: float) -> bool:
    ratio = value / of
    return abs(ratio - round(ratio)) < EPSILON


def _check_settings(source: VideoSource, chunk: float, overlap: float, interval: float) -> None:
    step = chunk - overlap
    if step <= 0:
        raise PreparationError("Chunk overlap must be smaller than the chunk duration.")
    if interval * source.frame_rate < 1 - EPSILON:
        raise PreparationError("The keyframe interval is shorter than one source frame.")
    # Aligned grids keep every candidate frame inside the chunks that list it.
    if not (_multiple(chunk, interval) and _multiple(step, interval)):
        raise PreparationError(
            "Chunk duration and chunk step must be multiples of the keyframe interval."
        )


def _video_end(video_start: float, video_end: float | None, duration: float) -> float:
    """Last instant with pictures: the stream's own end, never past the recording."""
    if not 0 <= video_start < duration:
        raise PreparationError("The video stream starts outside the recording duration.")
    if video_end is None:
        return duration
    if not video_start < video_end:
        raise PreparationError("The video stream ends before it starts.")
    return min(video_end, duration)


def _absolute(source: VideoSource, t: float) -> datetime:
    return source.recording_start + timedelta(seconds=t)


def plan_preparation(
    source: VideoSource,
    *,
    video_start: float,
    chunk_seconds: float,
    overlap_seconds: float,
    keyframe_interval: float,
    frames_per_batch: int,
    video_end: float | None = None,
) -> PreparationPlan:
    """Fixed-length provisional chunks with overlap and one candidate frame per interval.

    Chunks span the recording; frames are planned only up to `video_end`, the end of the
    video stream, when a longer audio track makes the container outlast the pictures.
    """
    _check_settings(source, chunk_seconds, overlap_seconds, keyframe_interval)
    if frames_per_batch < 1:
        raise PreparationError("A preparation batch needs at least one frame.")
    duration, period = source.duration_seconds, 1 / source.frame_rate
    last = _video_end(video_start, video_end, duration)

    # A target needs a decodable frame in [target, target + one frame period).
    frames: list[PlannedFrame] = []
    grid_index = math.ceil(video_start / keyframe_interval - EPSILON)
    while (target := grid_index * keyframe_interval) + period <= last + EPSILON:
        frames.append(PlannedFrame(grid_index, target, frame_id(source, target)))
        grid_index += 1
    if not frames:
        raise PreparationError("The recording is too short to sample a candidate frame.")

    step, chunks, members = chunk_seconds - overlap_seconds, [], []
    while True:
        start = len(chunks) * step
        end = min(start + chunk_seconds, duration)
        inside = [
            f for f in frames if start - EPSILON <= f.target < end - EPSILON
        ]  # half-open interval, as in the P01 timeline rules
        index = len(chunks)
        chunks.append(
            Chunk(
                producer_version=PRODUCER,
                video_id=source.video_id,
                camera_id=source.camera_id,
                index_revision_id=source.index_revision_id,
                t_start=start,
                t_end=end,
                t_start_abs=_absolute(source, start),
                t_end_abs=_absolute(source, end),
                chunk_id=f"{source.video_id}-{index:06d}",
                chunk_index=index,
                boundary_status="provisional",
                candidate_frame_ids=[f.frame_id for f in inside],
            )
        )
        members.append(inside)
        if end >= duration - EPSILON:
            break

    position = {f.frame_id: i for i, f in enumerate(frames)}
    batches = []
    for index, offset in enumerate(range(0, len(frames), frames_per_batch)):
        batch_frames = tuple(frames[offset : offset + frames_per_batch])
        done = offset + len(batch_frames)

        def owned(chunk_frames: list[PlannedFrame], low=offset, high=done) -> bool:
            # A chunk is emitted with the batch holding its last frame; frameless chunks
            # (possible only before a late stream start) go with the first batch.
            last = position[chunk_frames[-1].frame_id] if chunk_frames else 0
            return low <= last < high

        batch_chunks = tuple(c for c, m in zip(chunks, members, strict=True) if owned(m))
        batches.append(PlannedBatch(index, batch_frames, batch_chunks, done))
    return PreparationPlan(source, video_start, tuple(frames), tuple(chunks), tuple(batches))


_SHOWINFO = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+)")


@dataclass(frozen=True)
class DecodedFrame:
    planned: PlannedFrame
    t: float
    path: Path


def extract_frames(
    original: Path,
    frames: Sequence[PlannedFrame],
    frame_rate: float,
    destination: Path,
    settings: Settings,
    *,
    timeout_seconds: float,
    image_format: str = "jpg",
    window_seconds: float | None = None,
    max_gap_seconds: float = CV_MAX_GAP_SECONDS,
) -> list[DecodedFrame]:
    """Decode the first frame in each target's window in one bounded FFmpeg pass.

    `window_seconds` is `frame_window(cv_fps, interval)` in a job (one source frame period
    when omitted). A target without a frame in its window is skipped, as the CV stream
    skips an empty slot; missing targets covering more than `max_gap_seconds`, or no frame
    at all, fail as a damaged or irregular original.
    """
    if not frames:
        return []
    period = 1 / frame_rate
    window = period if window_seconds is None else window_seconds
    if window <= 0 or any(
        b.target - a.target < window - EPSILON
        for a, b in zip(frames, frames[1:], strict=False)  # consecutive pairs
    ):
        raise PreparationError("Candidate frame windows must be positive and not overlap.")
    # Accurate input seeking: filter time 0 is the seek position, so t = seek + pts_time.
    seek = max(0.0, frames[0].target - 1.0)
    span = frames[-1].target - seek + window + period
    # The first decoded frame of each window: later frames of the same window are skipped.
    windows = "+".join(
        f"between(t,{f.target - seek - 1e-4:.6f},{f.target - seek + window - 2e-4:.6f})"
        f"*(isnan(prev_selected_t)+lt(prev_selected_t,{f.target - seek - 1e-4:.6f}))"
        for f in frames
    )
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.glob("frame_*")):
        raise PreparationError("Each frame batch needs an empty output folder.")
    pattern = destination / f"frame_%06d.{image_format}"
    command = [
        settings.ffmpeg_binary,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        MEDIA_DEMUXERS,
        *PRESENTATION_TIMES,
        *_seek(seek),
        # Input duration: the demuxer stops after the span. As an output option it never
        # triggered (the select filter emits nothing later), so FFmpeg decoded to the end.
        "-t",
        f"{span:.6f}",
        "-i",
        str(original),
        "-map",
        "0:v:0",
        "-vf",
        f"select='{windows}',showinfo",
        "-fps_mode",
        "passthrough",
        "-map_metadata",
        "-1",
        *(["-q:v", "3"] if image_format == "jpg" else []),
        "-f",
        "image2",
        "-y",
        str(pattern),
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError as error:
        raise PreparationError("FFmpeg is unavailable. Rebuild the Python image.") from error
    except subprocess.TimeoutExpired as error:
        raise PreparationError("Frame extraction exceeded its time limit.") from error
    if result.returncode != 0:
        raise PreparationError("FFmpeg could not decode the requested frames of the original.")

    times = [
        seek + float(match.group(2))
        for match in _SHOWINFO.finditer(result.stderr[-MAX_DIAGNOSTIC_BYTES:])
    ]
    files = sorted(destination.glob(f"frame_*.{image_format}"))
    if len(times) != len(files):
        raise PreparationError(
            f"FFmpeg wrote {len(files)} images for {len(times)} decoded candidate frames."
        )
    found: dict[int, DecodedFrame] = {}
    for t, path in zip(times, files, strict=True):
        # Windows do not overlap, so a decoded time belongs to at most one target.
        index = next(
            (i for i, f in enumerate(frames) if f.target - 1e-3 <= t < f.target + window), None
        )
        if index is None or index in found:
            raise PreparationError(f"Frame decoded at {t:.3f}s; frame timing is irregular.")
        found[index] = DecodedFrame(frames[index], round(t, 6), path)

    def fail(reason: str) -> PreparationError:
        return PreparationError(
            f"Decoded {len(found)} of {len(frames)} candidate frames; {reason}"
            "the original is damaged or its frame timing is irregular."
        )

    if not found:
        raise fail("")
    run: list[PlannedFrame] = []
    for index, planned in enumerate([*frames, None]):
        if planned is not None and index not in found:
            run.append(planned)
            continue
        if run and run[-1].target + window - run[0].target > max_gap_seconds + EPSILON:
            raise fail(
                f"no frame from {run[0].target:.3f}s to {run[-1].target + window:.3f}s "
                f"(limit {max_gap_seconds:g}s); "
            )
        run = []
    return [found[i] for i in sorted(found)]


def frame_storage(source: VideoSource, frame: PlannedFrame) -> StorageReference:
    # Under videos/{id}/, so recording deletion and retention already remove it.
    return StorageReference(
        bucket=source.source.bucket,
        key=(
            f"videos/{source.video_id}/indexes/{source.index_revision_id}"
            f"/frames/{frame.frame_id}.jpg"
        ),
        content_type="image/jpeg",
    )


def frame_reference(source: VideoSource, decoded: DecodedFrame) -> FrameReference:
    return FrameReference(
        producer_version=PRODUCER,
        video_id=source.video_id,
        camera_id=source.camera_id,
        index_revision_id=source.index_revision_id,
        frame_id=decoded.planned.frame_id,
        t=decoded.t,
        t_abs=_absolute(source, decoded.t),
        width=source.width,
        height=source.height,
        storage=frame_storage(source, decoded.planned),
        # Nominal index from the average rate; exact for constant-rate originals.
        source_frame_index=round(decoded.t * source.frame_rate),
    )


# --- CV sampling stream (P08 input) ---------------------------------------------------
#
# Perception reads frames at `cv_fps` (5 FPS initially) without storing them. Slot k
# covers [k / cv_fps, (k + 1) / cv_fps); each slot yields the first decoded frame in it,
# identified with `frame_id(source, k / cv_fps)`. When the source rate is at least the
# CV rate this is the first frame at or after the slot start, so a CV frame and a
# candidate keyframe at the same instant share one ID.

PIXEL_BYTES = {"rgb24": 3, "bgr24": 3, "gray": 1}


@dataclass(frozen=True)
class CVBatch:
    index: int
    first_slot: int
    t_start: float  # slot-aligned seek position
    t_end: float  # exclusive
    expected: int  # slots with a decodable frame for a source at or above the CV rate


@dataclass(frozen=True)
class CVFrame:
    reference: FrameReference  # original viewpoint dimensions; not stored
    image: bytes  # packed rows, `pixel_format`, `width` x `height`
    width: int
    height: int
    pixel_format: str


def plan_cv_batches(
    source: VideoSource,
    *,
    video_start: float,
    cv_fps: float,
    frames_per_batch: int,
    video_end: float | None = None,
) -> tuple[CVBatch, ...]:
    if cv_fps <= 0:
        raise PreparationError("The CV sampling rate must be positive.")
    if frames_per_batch < 1:
        raise PreparationError("A CV batch needs at least one frame.")
    period = 1 / source.frame_rate
    duration = _video_end(video_start, video_end, source.duration_seconds)
    batches, slot = [], math.ceil(video_start * cv_fps - EPSILON)
    while (start := slot / cv_fps) + period <= duration + EPSILON:
        end = min((slot + frames_per_batch) / cv_fps, duration)
        expected = sum(
            1
            for k in range(slot, slot + frames_per_batch)
            if k / cv_fps < end - EPSILON and k / cv_fps + period <= duration + EPSILON
        )
        batches.append(CVBatch(len(batches), slot, start, end, expected))
        slot += frames_per_batch
    if not batches:
        raise PreparationError("The recording is too short to sample a CV frame.")
    return tuple(batches)


def _output_size(source: VideoSource, scale_width: int | None) -> tuple[int, int]:
    if scale_width is None or scale_width >= source.width:
        return source.width, source.height
    if scale_width < 2:
        raise PreparationError("The CV frame width must be at least 2 pixels.")
    width = scale_width - scale_width % 2
    height = max(2, int(source.height * width / source.width / 2 + 0.5) * 2)
    return width, height


def iter_cv_frames(
    original: Path,
    source: VideoSource,
    batch: CVBatch,
    settings: Settings,
    *,
    cv_fps: float,
    timeout_seconds: float,
    scale_width: int | None = None,
    pixel_format: str = "rgb24",
    max_gap_seconds: float = CV_MAX_GAP_SECONDS,
) -> Iterator[CVFrame]:
    """Stream one batch of CV frames from a single FFmpeg process, in time order.

    Each slot gets the first decoded frame inside it, with its real decoded time. A slot
    without a frame is skipped (variable-rate holes, duplicate timestamps); a run of
    missing slots longer than `max_gap_seconds`, inside or at either end of the batch,
    fails as a damaged or irregular original.
    """
    if pixel_format not in PIXEL_BYTES:
        raise PreparationError(f"Unsupported CV pixel format: {pixel_format}.")
    width, height = _output_size(source, scale_width)
    frame_bytes = width * height * PIXEL_BYTES[pixel_format]
    source_period, slot_eps = 1 / source.frame_rate, 1e-4
    span = batch.t_end - batch.t_start
    seek = max(0.0, batch.t_start - CV_SEEK_MARGIN_SECONDS)
    offset = batch.t_start - seek  # filter time 0 is the seek position
    rel = f"(t-{offset:.6f})"
    prev = f"(prev_selected_t-{offset:.6f})"
    chooser = (
        f"gte(t,{offset - EPSILON:.6f})*lt(t,{offset + span - slot_eps:.6f})*"
        f"(isnan(prev_selected_t)+"
        f"gt(floor({rel}*{cv_fps}+{slot_eps}),floor({prev}*{cv_fps}+{slot_eps})))"
    )
    slots = math.ceil(span * cv_fps - EPSILON)
    last_planned = (
        batch.first_slot + (batch.expected if regular_source(source, cv_fps) else slots) - 1
    )
    max_missing = math.floor(max_gap_seconds * cv_fps + EPSILON)

    def check_gap(missing: int, at: float) -> None:
        if missing > max_missing:
            raise PreparationError(
                f"No CV frame for {missing / cv_fps:.1f}s from {at:.3f}s (limit "
                f"{max_gap_seconds:g}s); the original is damaged or its frame timing is irregular."
            )

    filters = f"select='{chooser}',showinfo"
    if (width, height) != (source.width, source.height):
        filters += f",scale={width}:{height}"
    command = [
        settings.ffmpeg_binary,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        MEDIA_DEMUXERS,
        *PRESENTATION_TIMES,
        *_seek(seek),
        # Input duration, as in `extract_frames`: stop reading after the batch instead of
        # decoding the rest of the original for every batch.
        "-t",
        f"{offset + span + 2 * source_period:.6f}",
        "-i",
        str(original),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        filters,
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-pix_fmt",
        pixel_format,
        "pipe:1",
    ]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as error:
        raise PreparationError("FFmpeg is unavailable. Rebuild the Python image.") from error
    times: queue.Queue[float | None] = queue.Queue()
    timed_out = threading.Event()

    def read_times() -> None:
        assert process.stderr is not None
        try:
            for line in process.stderr:
                match = _SHOWINFO.search(line)
                if match:
                    times.put(float(match.group(2)))
        except (OSError, ValueError):
            pass
        finally:
            times.put(None)

    def expire() -> None:
        timed_out.set()
        process.kill()

    reader = threading.Thread(target=read_times, name="ffmpeg-showinfo", daemon=True)
    watchdog = threading.Timer(timeout_seconds, expire)
    reader.start()
    watchdog.start()
    delivered, last_slot = 0, batch.first_slot - 1
    try:
        assert process.stdout is not None
        while image := process.stdout.read(frame_bytes):
            if len(image) != frame_bytes:
                raise PreparationError("FFmpeg ended inside a CV frame.")
            relative = times.get(timeout=max(1.0, timeout_seconds))
            if relative is None:
                raise PreparationError("CV frame timing is unavailable from FFmpeg.")
            t = round(seek + relative, 6)
            slot = batch.first_slot + math.floor((relative - offset) * cv_fps + slot_eps)
            target = slot / cv_fps
            if slot <= last_slot or t < target - 1e-3:
                raise PreparationError(
                    f"CV frame for {target:.3f}s decoded at {t:.3f}s; frame timing is irregular."
                )
            check_gap(slot - last_slot - 1, (last_slot + 1) / cv_fps)
            last_slot = slot
            delivered += 1
            yield CVFrame(
                FrameReference(
                    producer_version=PRODUCER,
                    video_id=source.video_id,
                    camera_id=source.camera_id,
                    index_revision_id=source.index_revision_id,
                    frame_id=frame_id(source, target),
                    t=t,
                    t_abs=_absolute(source, t),
                    width=source.width,
                    height=source.height,
                    source_frame_index=round(t * source.frame_rate),
                ),
                image,
                width,
                height,
                pixel_format,
            )
        code = process.wait()
        if timed_out.is_set():
            raise PreparationError("CV frame extraction exceeded its time limit.")
        if code != 0:
            raise PreparationError("FFmpeg could not decode the CV frames of the original.")
        if delivered == 0 or last_planned - last_slot > max_missing:
            raise PreparationError(
                f"Decoded {delivered} of {batch.expected} CV frames; "
                "the original is damaged or its frame timing is irregular."
            )
    finally:
        watchdog.cancel()
        if process.poll() is None:
            process.kill()  # also when the consumer stops iterating early
        process.wait()
        for stream in (process.stdout, process.stderr):
            if stream:
                stream.close()
        reader.join()


def regular_source(source: VideoSource, cv_fps: float) -> bool:
    return source.frame_rate >= cv_fps - EPSILON
