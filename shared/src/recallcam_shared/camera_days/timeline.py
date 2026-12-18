"""Camera-day timeline: clip placement, P01 mappings and UCA annotation retiming.

Every clip is normalized to a whole number of frames at the output rate, so the
timeline is exact and reproducible from the specification and the source durations.
"""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from recallcam_shared.camera_days.models import CameraDaySpec, FootageManifest, FootageSource
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.preparation import CameraDayMapping

TOOL_VERSION = "p05-camera-days/0.1"
NAMESPACE = uuid5(NAMESPACE_URL, "recallcam:p05")
MIN_SECONDS, MAX_SECONDS = 2 * 3600, 8 * 3600
# Dataset clips have no capture clock; source-side absolute times use this nominal origin.
NOMINAL_SOURCE_ORIGIN = datetime(1970, 1, 1, tzinfo=UTC)
EPSILON = 1e-6


class CameraDayError(ValueError):
    pass


def camera_uuid(camera: str) -> UUID:
    return uuid5(NAMESPACE, f"camera/{camera}")


def source_uuid(dataset: str, source_id: str) -> UUID:
    return uuid5(NAMESPACE, f"source/{dataset}/{source_id}")


def camera_day_uuid(camera_day_id: str) -> UUID:
    return uuid5(NAMESPACE, f"camera-day/{camera_day_id}")


@dataclass(frozen=True)
class PlannedClip:
    index: int
    source: FootageSource
    t_in: float
    frames: int
    target_start: float
    target_end: float

    @property
    def t_out(self) -> float:
        return self.t_in + (self.target_end - self.target_start)


@dataclass(frozen=True)
class CameraDayPlan:
    spec: CameraDaySpec
    clips: tuple[PlannedClip, ...]
    frames: int

    @property
    def duration(self) -> float:
        return self.frames / self.spec.output.frame_rate

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.spec.timezone)

    @property
    def start_abs(self) -> datetime:
        return self.spec.start.replace(tzinfo=self.zone)

    def absolute(self, t: float) -> datetime:
        """Offset-aware camera time; elapsed seconds are counted in UTC across DST."""
        return (self.start_abs.astimezone(UTC) + timedelta(seconds=t)).astimezone(self.zone)

    def local(self, t: float) -> datetime:
        return self.absolute(t).replace(tzinfo=None)

    @property
    def camera_id(self) -> UUID:
        return camera_uuid(self.spec.camera)

    @property
    def video_id(self) -> UUID:
        return camera_day_uuid(self.spec.camera_day_id)

    def mappings(self) -> list[CameraDayMapping]:
        out = []
        for clip in self.clips:
            length = clip.target_end - clip.target_start
            nominal = NOMINAL_SOURCE_ORIGIN + timedelta(seconds=clip.t_in)
            out.append(
                CameraDayMapping(
                    producer_version=TOOL_VERSION,
                    mapping_id=uuid5(self.video_id, f"clip/{clip.index}"),
                    camera_id=self.camera_id,
                    source_video_id=source_uuid(clip.source.dataset, clip.source.source_id),
                    target_video_id=self.video_id,
                    dataset=clip.source.dataset,
                    licence_reference=f"configs/footage/manifest.json#{clip.source.dataset}",
                    source=TimeRange(
                        t_start=clip.t_in,
                        t_end=clip.t_out,
                        t_start_abs=nominal,
                        t_end_abs=nominal + timedelta(seconds=length),
                    ),
                    target=TimeRange(
                        t_start=clip.target_start,
                        t_end=clip.target_end,
                        t_start_abs=self.absolute(clip.target_start),
                        t_end_abs=self.absolute(clip.target_end),
                    ),
                )
            )
        return out

    def fingerprint(self) -> str:
        """Hash of everything that determines the timeline and the encoded video."""
        body = {
            "tool": TOOL_VERSION,
            "spec": self.spec.model_dump(mode="json"),
            "clips": [[c.source.source_id, c.source.sha256, c.t_in, c.frames] for c in self.clips],
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def plan_camera_day(
    spec: CameraDaySpec,
    manifest: FootageManifest,
    durations: Mapping[str, float],
    *,
    allow_short: bool = False,
) -> CameraDayPlan:
    """Place clips back to back. `durations` are probed source durations in seconds."""
    if spec.dataset not in {d.dataset for d in manifest.datasets}:
        raise CameraDayError(f"Dataset {spec.dataset} has no recorded terms.")
    local = spec.start.replace(tzinfo=ZoneInfo(spec.timezone))
    if local.astimezone(UTC).astimezone(local.tzinfo).replace(tzinfo=None) != spec.start:
        raise CameraDayError("The local start time does not exist in this time zone (DST gap).")
    seen: set[str] = set()
    fps, clips, cursor = spec.output.frame_rate, [], 0
    for index, clip in enumerate(spec.clips):
        if clip.source_id in seen:
            raise CameraDayError(f"{clip.source_id} appears twice; events would repeat.")
        seen.add(clip.source_id)
        try:
            source = manifest.source(clip.source_id)
        except KeyError as error:
            raise CameraDayError(f"{clip.source_id} is not in the footage manifest.") from error
        if source.dataset != spec.dataset:
            raise CameraDayError(f"{clip.source_id} belongs to another dataset.")
        if clip.source_id not in durations:
            raise CameraDayError(f"The duration of {clip.source_id} is unknown.")
        end = durations[clip.source_id] if clip.t_out is None else clip.t_out
        if end > durations[clip.source_id] + EPSILON:
            raise CameraDayError(f"{clip.source_id} ends before t_out={clip.t_out}.")
        frames = math.floor((end - clip.t_in) * fps + EPSILON)
        if frames < 1:
            raise CameraDayError(f"{clip.source_id} has no whole frame after trimming.")
        clips.append(
            PlannedClip(index, source, clip.t_in, frames, cursor / fps, (cursor + frames) / fps)
        )
        cursor += frames
    plan = CameraDayPlan(spec, tuple(clips), cursor)
    if not allow_short and not MIN_SECONDS <= plan.duration <= MAX_SECONDS:
        raise CameraDayError(
            f"A camera-day must last 2 to 8 hours; this plan lasts {plan.duration / 3600:.2f} h."
        )
    return plan


# --- Annotations ------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceAnnotation:
    source_id: str
    t_start: float
    t_end: float
    text: str


def load_uca(data: Mapping) -> list[SourceAnnotation]:
    """UCA JSON: {"Abuse043_x264": {"duration", "timestamps": [[s, e]], "sentences": []}}."""
    out = []
    for source_id, entry in data.items():
        stamps, sentences = entry.get("timestamps", []), entry.get("sentences", [])
        if len(stamps) != len(sentences):
            raise CameraDayError(f"UCA entry {source_id} has unpaired timestamps and sentences.")
        for (start, end), text in zip(stamps, sentences, strict=True):
            if end > start:
                out.append(SourceAnnotation(source_id, float(start), float(end), text.strip()))
    return out


def retime(plan: CameraDayPlan, annotations: list[SourceAnnotation], dataset: str) -> list[dict]:
    """Move source intervals onto the camera-day; clip them to each trimmed segment."""
    by_source = {c.source.source_id: c for c in plan.clips}
    out = []
    for item in annotations:
        clip = by_source.get(item.source_id)
        if clip is None:
            continue
        start, end = max(item.t_start, clip.t_in), min(item.t_end, clip.t_out)
        if end - start <= EPSILON:
            continue
        t_start = clip.target_start + start - clip.t_in
        t_end = clip.target_start + end - clip.t_in
        out.append(
            {
                "camera_day_id": plan.spec.camera_day_id,
                "camera": plan.spec.camera,
                "dataset": dataset,
                "source_id": item.source_id,
                "source_t_start": item.t_start,
                "source_t_end": item.t_end,
                "clipped": (start, end) != (item.t_start, item.t_end),
                "t_start": round(t_start, 6),
                "t_end": round(t_end, 6),
                "t_start_abs": plan.absolute(t_start).isoformat(),
                "t_end_abs": plan.absolute(t_end).isoformat(),
                "text": item.text,
            }
        )
    return sorted(out, key=lambda a: (a["t_start"], a["t_end"], a["source_id"]))


def survqa_entry(plan: CameraDayPlan) -> dict:
    """Camera-day record in the R15 SurvQA manifest format (local clock)."""
    return {
        "id": plan.spec.camera_day_id,
        "camera": plan.spec.camera,
        "dataset": plan.spec.dataset,
        "timezone": plan.spec.timezone,
        "start": plan.local(0).isoformat(timespec="seconds"),
        "end": plan.local(plan.duration).isoformat(timespec="seconds"),
        "simulated_timeline": True,
        "sources": [c.source.source_id for c in plan.clips],
        "split": None,
    }
