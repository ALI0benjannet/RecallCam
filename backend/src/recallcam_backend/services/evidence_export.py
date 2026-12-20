"""R13 evidence package: the cited clips cut from the originals, and a JSON report.

Originals are copied to private scratch storage first, as for uploads: FFmpeg never receives
a storage URL. The clips are re-encoded so that they start and end at the cited times.
"""

import hashlib
import json
import re
import subprocess
import time
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from recallcam_backend.security import Principal
from recallcam_backend.services.query_history import ANSWERED_STATUSES, question_clips
from recallcam_shared.database.models import Camera, QueryClip, QueryLog, User, Video
from recallcam_shared.media import MEDIA_DEMUXERS, InvalidMedia, MediaToolUnavailable
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage

MAX_CLIPS = 20
MAX_TOTAL_SECONDS = 900
TIME_LIMIT_SECONDS = 600
DELETED = "A recording of this evidence has been deleted."


def choose_clips(session: Session, row: QueryLog, clip_ids: list[str] | None) -> list[QueryClip]:
    """By default the cited clips, or all returned clips when the answer cites none."""
    if row.status not in ANSWERED_STATUSES:
        raise HTTPException(status_code=409, detail="This question has no evidence to export.")
    clips = question_clips(session, row.query_id)
    if clip_ids is None:
        chosen = ([c for c in clips if c.cited] or clips)[:MAX_CLIPS]
    else:
        chosen = [c for c in clips if c.clip_id in set(clip_ids)]
        if len(chosen) != len(set(clip_ids)):
            raise HTTPException(status_code=404, detail="Clip not found for this question.")
    if not chosen:
        raise HTTPException(status_code=409, detail="This question has no evidence to export.")
    if sum(c.t_end - c.t_start for c in chosen) > MAX_TOTAL_SECONDS:
        raise HTTPException(
            status_code=422, detail="The clips last more than 15 minutes in total. Choose fewer."
        )
    return chosen


def build_package(
    session: Session,
    row: QueryLog,
    clips: list[QueryClip],
    current: Principal,
    settings: Settings,
    folder: Path,
) -> Path:
    deadline = time.monotonic() + TIME_LIMIT_SECONDS
    by_video = defaultdict(list)
    for clip in clips:
        by_video[clip.video_id].append(clip)
    found = {
        video.video_id: (video, camera)
        for video, camera in session.execute(
            select(Video, Camera)
            .join(Camera)
            .where(Video.video_id.in_(by_video), Video.upload_state == "ready")
        )
    }
    if len(found) != len(by_video):
        raise HTTPException(status_code=409, detail=DELETED)
    asker = session.get(User, row.user_id) if row.user_id else None
    question = {
        "query_id": str(row.query_id),
        "question": row.question,
        "purpose": row.purpose,
        "asked_by": asker.display_name if asker else "Former account",
        "asked_at": row.asked_at.isoformat(),
        "status": row.status,
        "answer": row.text,
        "model": row.model,
        "prompt_version": row.prompt_version,
    }
    sources = {
        video_id: {
            "video_id": str(video_id),
            "title": video.title,
            "camera": camera.name,
            "timezone": video.recording_timezone,
            "original_sha256": video.sha256,
        }
        for video_id, (video, camera) in found.items()
    }
    objects = {v.video_id: (v.source_bucket, v.object_key, v.byte_size) for v, _ in found.values()}
    # Keep the loaded records, but no database connection during the transfer and encoding.
    session.expunge_all()
    session.rollback()

    store = S3Storage(settings)
    described = {}
    package = folder / "evidence.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_STORED) as archive:
        for video_id, video_clips in by_video.items():
            bucket, key, size = objects[video_id]
            original = folder / "original"
            store.download(bucket, key, original, size or settings.upload_max_bytes)
            for clip in video_clips:
                name = _file_name(clip, sources[video_id])
                output = folder / name
                cut_clip(original, output, clip.t_start, clip.t_end, settings, deadline)
                described[clip.clip_id] = {
                    "clip_id": clip.clip_id,
                    "file": name,
                    "sha256": _sha256(output),
                    "cited": clip.cited,
                    "start": clip.t_start_abs.isoformat(),
                    "end": clip.t_end_abs.isoformat(),
                    "seconds_from_recording_start": [clip.t_start, clip.t_end],
                    "caption": (clip.record or {}).get("caption"),
                    "source": sources[video_id],
                }
                archive.write(output, name)
                output.unlink()
            original.unlink()
        report = {
            "schema_version": "1.0",
            "exported_by": current.display_name,
            "exported_at": datetime.now(UTC).isoformat(),
            "note": "Clips are re-encoded copies. The original is identified by its SHA-256.",
            "question": question,
            "clips": [described[clip.clip_id] for clip in clips],
        }
        archive.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2))
    if _ready_count(session, objects) != len(objects):
        raise HTTPException(status_code=409, detail=DELETED)
    return package


def _ready_count(session: Session, video_ids) -> int:
    return session.scalar(
        select(func.count())
        .select_from(Video)
        .where(Video.video_id.in_(video_ids), Video.upload_state == "ready")
    )


def cut_clip(
    source: Path, output: Path, start: float, end: float, settings: Settings, deadline: float
) -> None:
    remaining = deadline - time.monotonic()
    try:
        if remaining <= 0:
            raise subprocess.TimeoutExpired("ffmpeg", TIME_LIMIT_SECONDS)
        result = subprocess.run(
            [
                settings.ffmpeg_binary,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                MEDIA_DEMUXERS,
                "-threads",
                "2",
                "-ss",
                f"{start:.3f}",
                "-i",
                str(source),
                "-t",
                f"{end - start:.3f}",
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                "-threads",
                "2",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                "-y",
                str(output),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=remaining,
            check=False,
        )
    except FileNotFoundError as error:
        raise MediaToolUnavailable(
            "FFmpeg is unavailable. Rebuild the Python application image."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise InvalidMedia("The export took too long. Export fewer clips.") from error
    if result.returncode or not output.exists() or not output.stat().st_size:
        raise InvalidMedia("A clip could not be cut from its recording.")


def _file_name(clip: QueryClip, source: dict) -> str:
    start = clip.t_start_abs.astimezone(ZoneInfo(source["timezone"]))
    camera = re.sub(r"[^A-Za-z0-9]+", "-", source["camera"]).strip("-")[:40] or "camera"
    return f"{clip.clip_id}_{camera}_{start:%Y%m%dT%H%M%S}.mp4"


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
