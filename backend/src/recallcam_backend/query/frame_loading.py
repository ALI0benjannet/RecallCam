"""Private R10 originals and bounded query-time decoding. No live route registration."""

import hashlib
import math
import re
import struct
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from recallcam_backend.query.authorization import AccessDenied, Caller, build_scope
from recallcam_backend.query.catalogue import load_catalogue
from recallcam_backend.query.inspection import InspectionFrame
from recallcam_backend.query.tools.base import ToolError
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.preparation import FrameReference, VideoSource
from recallcam_shared.contracts.query import QueryPlan
from recallcam_shared.database.models import User, Video
from recallcam_shared.inference.vlm import VLMImage
from recallcam_shared.media import MEDIA_DEMUXERS, InvalidMedia, MediaToolUnavailable, probe_video
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import StorageUnavailable

PRODUCER = "r10-frames/1.0"
_PTS = re.compile(rb"\bn:\s*0\s+pts:\s*-?\d+\s+pts_time:([-+0-9.eE]+)")


@dataclass(frozen=True)
class InspectionOriginal:
    source: VideoSource
    byte_size: int
    sha256: str

    def validate(self, clip: EvidenceItem) -> "InspectionOriginal":
        try:
            source = VideoSource.model_validate(self.source.model_dump())
            if (
                (source.video_id, source.camera_id, source.index_revision_id)
                != (clip.video_id, clip.clip.camera_id, clip.index_revision_id)
                or not source.source.key.startswith(f"videos/{source.video_id}/")
                or not isinstance(self.byte_size, int)
                or isinstance(self.byte_size, bool)
                or self.byte_size <= 0
                or source.width * source.height > 33_554_432
                or not re.fullmatch(r"[0-9a-f]{64}", self.sha256)
                or clip.t_end > source.duration_seconds + 0.001
                or abs((clip.t_start_abs - source.recording_start).total_seconds() - clip.t_start)
                > 0.001
            ):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ToolError(
                "Inspection original does not match the candidate and timeline."
            ) from None
        return InspectionOriginal(source, self.byte_size, self.sha256)


class OriginalResolver(Protocol):
    def resolve(self, clip: EvidenceItem, *, timeout: float) -> InspectionOriginal:
        """Authorize and resolve afresh; called again before returning frames."""
        ...


class OriginalStore(Protocol):
    def download_bounded(
        self,
        bucket: str,
        key: str,
        destination: Path,
        max_bytes: int,
        *,
        expected_bytes: int,
        timeout_seconds: float,
    ) -> None: ...


@dataclass(frozen=True)
class PostgresInspectionOriginals:
    factory: sessionmaker
    caller: Caller
    plan: QueryPlan

    def resolve(self, clip: EvidenceItem, *, timeout: float) -> InspectionOriginal:
        try:
            plan = QueryPlan.model_validate(self.plan.model_dump())
            with self.factory() as session:
                session.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(max(1, int(timeout * 1000)))},
                )
                account = session.get(User, self.caller.user_id)
                if not account or not account.is_active or account.role != self.caller.role.value:
                    raise ToolError("The inspection account is no longer available.")
                catalogue = load_catalogue(session)
                scope = build_scope(self.caller, plan, catalogue)
                state = catalogue.recordings.get(clip.video_id)
                if (
                    not state
                    or state.published_revision_id != clip.index_revision_id
                    or state.camera_id != clip.clip.camera_id
                    or state.camera_id not in scope.camera_ids
                    or (scope.t_start_abs and clip.t_start_abs < scope.t_start_abs)
                    or (scope.t_end_abs and clip.t_end_abs > scope.t_end_abs)
                ):
                    raise ToolError("This candidate is outside the published inspection scope.")
                row = session.execute(
                    select(Video).where(Video.video_id == clip.video_id)
                ).scalar_one()
                if (
                    not row.duration_seconds
                    or not row.recording_end
                    or abs(
                        (row.recording_end - row.recording_start).total_seconds()
                        - row.duration_seconds
                    )
                    > 0.001
                ):
                    raise ToolError("The inspection recording timeline is incomplete.")
                result = InspectionOriginal(
                    VideoSource(
                        producer_version=PRODUCER,
                        video_id=row.video_id,
                        camera_id=row.camera_id,
                        index_revision_id=clip.index_revision_id,
                        recording_start=row.recording_start,
                        duration_seconds=row.duration_seconds,
                        width=row.width,
                        height=row.height,
                        frame_rate=row.frame_rate,
                        source={
                            "bucket": row.source_bucket,
                            "key": row.object_key,
                            "content_type": row.content_type,
                        },
                    ),
                    row.byte_size,
                    row.sha256,
                )
                return result.validate(clip)
        except AccessDenied as error:
            raise ToolError(str(error)) from None
        except (SQLAlchemyError, ValidationError, ValueError, TypeError):
            raise ToolError("Inspection recording metadata is unavailable.") from None


def _run_frame(command: list[str], timeout: float) -> bytes:
    """Drain diagnostics with a strict memory cap and kill/reap on every failure."""
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
    except OSError:
        raise ToolError("FFmpeg is unavailable for clip inspection.") from None
    diagnostic = bytearray()
    overflow = threading.Event()

    def drain():
        while chunk := process.stderr.read(4096):
            if len(diagnostic) + len(chunk) > 65536:
                overflow.set()
                process.kill()
                break
            diagnostic.extend(chunk)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("Clip frame extraction exceeded its time budget.") from None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        reader.join()
        process.stderr.close()
    if process.returncode or overflow.is_set():
        raise ToolError("FFmpeg could not decode the candidate safely.")
    return bytes(diagnostic)


class PrivateClipFrameSource:
    def __init__(
        self,
        resolver: OriginalResolver,
        storage: OriginalStore,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.monotonic,
        frame_limit: int | None = None,
    ):
        self.resolver, self.storage, self.settings, self.clock = resolver, storage, settings, clock
        self.frame_limit = settings.vlm_max_frames if frame_limit is None else frame_limit

    def frames(
        self, clip: EvidenceItem, *, max_frames: int, timeout: float, fps: float | None = None
    ) -> list[InspectionFrame]:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ToolError("Frame loading needs a positive finite time budget.")
        if (
            isinstance(max_frames, bool)
            or not isinstance(max_frames, int)
            or not 1 <= max_frames <= self.frame_limit
        ):
            raise ToolError("Frame loading needs a bounded frame count.")
        if fps is not None and (
            isinstance(fps, bool)
            or not isinstance(fps, (int, float))
            or not math.isfinite(fps)
            or not 0 < fps <= 2
        ):
            raise ToolError("Frame loading needs a bounded sampling rate.")
        deadline = self.clock() + timeout

        def remaining():
            left = deadline - self.clock()
            if left <= 0:
                raise ToolError("The frame loading time budget expired.")
            return left

        try:
            clip = EvidenceItem.model_validate(clip.model_dump(exclude={"id"}))
            if clip.t_end - clip.t_start > 150:
                raise ToolError("This clip is too long to inspect.")
            original = self.resolver.resolve(clip, timeout=remaining()).validate(clip)
            if original.byte_size > self.settings.inspection_max_original_bytes:
                raise ToolError("The original exceeds the inspection staging byte limit.")
            self.settings.data_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix="inspection-", dir=self.settings.data_dir
            ) as folder:
                root = Path(folder)
                path = root / "original.video"
                source = original.source
                self.storage.download_bounded(
                    source.source.bucket,
                    source.source.key,
                    path,
                    self.settings.inspection_max_original_bytes,
                    expected_bytes=original.byte_size,
                    timeout_seconds=remaining(),
                )
                if path.stat().st_size != original.byte_size:
                    raise ToolError("The inspection original size has changed.")
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    while block := stream.read(1024**2):
                        remaining()
                        digest.update(block)
                if digest.hexdigest() != original.sha256:
                    raise ToolError("The inspection original checksum has changed.")
                info = probe_video(
                    path,
                    self.settings.model_copy(
                        update={
                            "media_probe_timeout_seconds": min(
                                self.settings.media_probe_timeout_seconds, remaining()
                            )
                        }
                    ),
                )
                if (info.width, info.height) != (source.width, source.height) or abs(
                    info.duration - source.duration_seconds
                ) > 0.1:
                    raise ToolError(
                        "The decoded original metadata no longer matches the recording."
                    )
                frames = []
                span = clip.t_end - clip.t_start
                count = min(max_frames, max(1, int(span * source.frame_rate)))
                if fps is not None:
                    count = math.ceil(span * fps)
                    if count > max_frames:
                        raise ToolError("The grounding window exceeds its frame limit.")
                for i in range(count):
                    target = clip.t_start + (span * i / count if fps is None else i / fps)
                    output = root / "frame.png"
                    diagnostic = _run_frame(
                        [
                            self.settings.ffmpeg_binary,
                            "-nostdin",
                            "-hide_banner",
                            "-nostats",
                            "-v",
                            "info",
                            "-xerror",
                            "-copyts",
                            "-protocol_whitelist",
                            "file",
                            "-format_whitelist",
                            MEDIA_DEMUXERS,
                            "-threads",
                            "1",
                            "-ss",
                            f"{target:.6f}",
                            "-i",
                            str(path),
                            "-map",
                            "0:V:0",
                            "-an",
                            "-sn",
                            "-dn",
                            "-frames:v",
                            "1",
                            "-filter_threads",
                            "1",
                            "-vf",
                            f"select='eq(n,0)',showinfo,scale={self.settings.inspection_max_edge}:{self.settings.inspection_max_edge}:force_original_aspect_ratio=decrease",
                            "-fps_mode",
                            "passthrough",
                            "-map_metadata",
                            "-1",
                            "-threads",
                            "1",
                            "-fs",
                            str(self.settings.vlm_max_image_bytes + 1),
                            "-y",
                            str(output),
                        ],
                        remaining(),
                    )
                    matches = list(_PTS.finditer(diagnostic))
                    if len(matches) != 1:
                        raise ToolError("FFmpeg did not return an unambiguous source timestamp.")
                    t = round(float(matches[0].group(1)) - info.container_start, 6)
                    if (
                        not math.isfinite(t)
                        or t < target - 0.001
                        or not clip.t_start <= t < clip.t_end
                    ):
                        raise ToolError("The decoded frame lies outside the candidate timeline.")
                    if frames and t <= frames[-1].reference.t:
                        if t == frames[-1].reference.t:
                            continue
                        raise ToolError("The original frame timestamps are not monotonic.")
                    with output.open("rb") as stream:
                        image = stream.read(self.settings.vlm_max_image_bytes + 1)
                    if (
                        len(image) > self.settings.vlm_max_image_bytes
                        or len(image) < 24
                        or image[:8] != b"\x89PNG\r\n\x1a\n"
                    ):
                        raise ToolError("The decoded image exceeds its bounds or is invalid.")
                    width, height = struct.unpack(">II", image[16:24])
                    if (
                        not 0 < width <= self.settings.inspection_max_edge
                        or not 0 < height <= self.settings.inspection_max_edge
                    ):
                        raise ToolError("The decoded frame dimensions exceed their bounds.")
                    frame_id = uuid5(
                        NAMESPACE_URL,
                        f"recallcam:{PRODUCER}:{source.video_id}:{source.index_revision_id}:{original.sha256}:{t:.6f}:{width}:{height}",
                    )
                    frames.append(
                        InspectionFrame(
                            FrameReference(
                                producer_version=PRODUCER,
                                video_id=source.video_id,
                                camera_id=source.camera_id,
                                index_revision_id=source.index_revision_id,
                                frame_id=frame_id,
                                t=t,
                                t_abs=source.recording_start + timedelta(seconds=t),
                                width=width,
                                height=height,
                            ),
                            VLMImage(image, "image/png"),
                        )
                    )
                    remaining()
                current = self.resolver.resolve(clip, timeout=remaining()).validate(clip)
                if current != original:
                    raise ToolError("The inspection original changed while loading frames.")
                remaining()
                return frames
        except (
            StorageUnavailable,
            InvalidMedia,
            MediaToolUnavailable,
            OSError,
            ValidationError,
            ValueError,
        ):
            raise ToolError("The private inspection frames are unavailable.") from None
