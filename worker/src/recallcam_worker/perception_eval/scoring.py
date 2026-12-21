"""Scores of P08 observations, P09 events and P09 selections against floor ground truth.

Ground truth goes through the same rules as predictions. Annotated floor positions are
projected into the image, sampled on the CV frame grid and fed as one track per person to
the P09 `EventExtractor` with the job's camera configuration. Expected crossings therefore
use exactly the line segment, direction and hysteresis that the predicted events use.

Only annotated people are known. A predicted person that matches nobody can be a false
detection or an unannotated person, so it is reported as `unmatched`, not as an error.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from recallcam_shared.contracts.enums import EventType, ObjectClass
from recallcam_shared.contracts.perception import BoundingBox, CameraConfiguration, Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.track_observations import TrackObservation

from ..events import ChunkWindow, EventExtractor, EventSettings, ground_point
from .citic import VIDEO_FPS, CameraModel, GroundTruthPoint

# Synthetic box for a ground-truth person: only its bottom centre (the ground point) is used.
_BOX_WIDTH = 0.04
_BOX_HEIGHT = 0.15


@dataclass(frozen=True)
class Sighting:
    """An annotated person visible to the camera at one CV frame."""

    t: float
    person: int
    x: float  # normalized image ground point
    y: float


def sightings(
    points: Iterable[GroundTruthPoint], camera: CameraModel, *, cv_fps: float
) -> list[Sighting]:
    """Ground truth on the CV frame grid (t = k / cv_fps), where the camera sees the floor point."""
    step = VIDEO_FPS / cv_fps
    result = []
    for point in points:
        k = point.frame / step
        if abs(k - round(k)) > 1e-6:
            continue
        seen = camera.sees(point.x, point.y)
        if seen is not None:
            result.append(Sighting(round(k) / cv_fps, point.person, *seen))
    return sorted(result, key=lambda s: (s.t, s.person))


def _box(sighting: Sighting) -> BoundingBox:
    height = min(_BOX_HEIGHT, sighting.y)
    left = min(max(sighting.x - _BOX_WIDTH / 2, 0.0), 1.0 - _BOX_WIDTH)
    if height <= 0:
        height, top = 1e-6, sighting.y - 1e-6
    else:
        top = sighting.y - height
    return BoundingBox(x=left, y=top, width=_BOX_WIDTH, height=height)


def oracle_events(
    truth: Sequence[Sighting],
    camera: CameraConfiguration,
    chunks: Sequence[Chunk],
    *,
    cv_fps: float,
    video_id: UUID,
    revision: UUID,
    start: datetime,
    settings: EventSettings | None = None,
) -> list[Event]:
    """Events that the ground truth produces under the job's P07/P09 rules."""
    if not chunks:
        return []
    extractor = EventExtractor(
        camera=camera,
        chunks=[ChunkWindow(c.chunk_id, c.t_start, c.t_end) for c in chunks],
        cv_fps=cv_fps,
        recording_end=max(c.t_end for c in chunks),
        settings=settings,
    )
    events: list[Event] = []
    for sighting in sorted(truth, key=lambda s: (s.t, s.person)):
        observation = TrackObservation(
            producer_version="ground-truth",
            video_id=video_id,
            camera_id=camera.camera_id,
            index_revision_id=revision,
            frame_id=uuid5(NAMESPACE_URL, f"{video_id}/{sighting.t:.3f}"),
            detection_id=uuid5(NAMESPACE_URL, f"{video_id}/{sighting.t:.3f}/{sighting.person}"),
            track_id=sighting.person,
            t=sighting.t,
            t_abs=start + timedelta(seconds=sighting.t),
            bbox=_box(sighting),
        )
        events.extend(extractor.observe(observation, ObjectClass.PERSON.value, 1.0))
    for person in sorted({s.person for s in truth}):
        events.extend(extractor.end(person, video_id, camera.camera_id, revision))
    return sorted(events, key=lambda e: (e.t, e.event_type.value))


def score_observations(
    truth: Sequence[Sighting],
    observations: Sequence[TrackObservation],
    person_tracks: set[int],
    *,
    aspect: float,
    max_distance: float = 0.1,
) -> dict:
    """Frame-level matching of annotated people to predicted person ground points.

    Distances are in frame heights (x is scaled by the width/height ``aspect``). Each frame
    is matched greedily by increasing distance, at most one prediction per person.
    """
    by_t: dict[float, list[TrackObservation]] = defaultdict(list)
    for observation in observations:
        if observation.track_id in person_tracks:
            by_t[round(observation.t, 3)].append(observation)
    truth_by_t: dict[float, list[Sighting]] = defaultdict(list)
    for sighting in truth:
        truth_by_t[round(sighting.t, 3)].append(sighting)

    matched = 0
    distances: list[float] = []
    assigned: dict[int, list[int]] = defaultdict(list)  # person → matched track per frame
    track_people: dict[int, Counter] = defaultdict(Counter)  # track → matched frames per person
    for t in sorted(set(truth_by_t) | set(by_t)):
        pairs = []
        for sighting in truth_by_t.get(t, []):
            for observation in by_t.get(t, []):
                point = ground_point(observation)
                distance = math.hypot((point.x - sighting.x) * aspect, point.y - sighting.y)
                if distance <= max_distance:
                    pairs.append((distance, sighting.person, observation.track_id))
        used_people, used_tracks = set(), set()
        for distance, person, track in sorted(pairs):
            if person in used_people or track in used_tracks:
                continue
            used_people.add(person)
            used_tracks.add(track)
            matched += 1
            distances.append(distance)
            assigned[person].append(track)
            track_people[track][person] += 1

    predicted = sum(len(v) for v in by_t.values())
    people = {}
    for person in sorted({s.person for s in truth}):
        tracks = assigned.get(person, [])
        switches = sum(1 for a, b in zip(tracks, tracks[1:], strict=False) if a != b)
        people[str(person)] = {
            "sightings": sum(1 for s in truth if s.person == person),
            "matched": len(tracks),
            "tracks": len(set(tracks)),
            "identity_switches": switches,
        }
    return {
        "ground_truth": len(truth),
        "matched": matched,
        "recall": _ratio(matched, len(truth)),
        "predicted": predicted,
        "unmatched_predicted": predicted - matched,
        "mean_distance": round(sum(distances) / len(distances), 4) if distances else None,
        "identity_switches": sum(p["identity_switches"] for p in people.values()),
        "people": people,
        # Keys are strings so the report stays JSON; values: matched frames per person.
        "track_people": {
            str(track): {str(k): v for k, v in sorted(c.items())}
            for track, c in sorted(track_people.items())
        },
    }


REGIONS = ("upper", "lower")


def score_colours(
    tracks: Sequence[Track],
    track_people: dict[str, dict[str, int]],
    outfits: dict[int, dict[str, frozenset[str]]],
    *,
    min_frames: int = 5,
) -> dict:
    """P08 colour attributes of person tracks against each annotated person's clothing.

    A track belongs to the person it was matched to in most frames, if at least
    ``min_frames``; shorter fragments are counted apart. ``outfits`` maps a person to the
    colours accepted for each region. Accuracy is over tracks that named a colour; coverage
    is the share that did. ``frame_weighted`` weights each track by its matched frames.
    """
    by_id = {t.track_id: t for t in tracks}
    result: dict = {"min_frames": min_frames, "short_tracks": 0, "tracks": []}
    totals = {
        region: {"evaluated": 0, "named": 0, "correct": 0, "frames": 0, "frames_correct": 0,
                 "frames_named": 0, "confusion": defaultdict(Counter)}
        for region in REGIONS
    }  # fmt: skip
    for key, people in sorted(track_people.items(), key=lambda item: int(item[0])):
        person, frames = max(((int(p), n) for p, n in people.items()), key=lambda x: (x[1], -x[0]))
        if frames < min_frames or person not in outfits or int(key) not in by_id:
            result["short_tracks"] += 1
            continue
        attributes = by_id[int(key)].attributes
        row = {"track": int(key), "person": person, "frames": frames}
        for region in REGIONS:
            colour = getattr(attributes, f"{region}_colour")
            accepted = outfits[person][region]
            total = totals[region]
            total["evaluated"] += 1
            total["frames"] += frames
            named = colour.value if colour is not None else None
            row[region] = named
            if named is None:
                continue
            total["named"] += 1
            total["frames_named"] += frames
            total["confusion"]["/".join(sorted(accepted))][named] += 1
            if named in accepted:
                total["correct"] += 1
                total["frames_correct"] += frames
        result["tracks"].append(row)
    for region, total in totals.items():
        result[region] = {
            "evaluated": total["evaluated"],
            "named": total["named"],
            "coverage": _ratio(total["named"], total["evaluated"]),
            "correct": total["correct"],
            "accuracy": _ratio(total["correct"], total["named"]),
            "frame_weighted_accuracy": _ratio(total["frames_correct"], total["frames_named"]),
            "confusion": {k: dict(v) for k, v in sorted(total["confusion"].items())},
        }
    return result


def score_events(
    truth: Sequence[Event], predicted: Sequence[Event], *, tolerance: float = 2.0
) -> dict:
    """Entry/exit counts and time-matched events (same type, |Δt| ≤ ``tolerance`` s)."""
    result = {}
    for kind in (EventType.ENTRY, EventType.EXIT):
        expected = sorted(e.t for e in truth if e.event_type == kind)
        found = sorted(e.t for e in predicted if e.event_type == kind)
        free = list(found)
        matched = []
        for t in expected:
            candidates = [f for f in free if abs(f - t) <= tolerance]
            if candidates:
                best = min(candidates, key=lambda f: abs(f - t))
                free.remove(best)
                matched.append(round(best - t, 2))
        result[kind.value] = {
            "ground_truth": len(expected),
            "predicted": len(found),
            "matched": len(matched),
            "missed": len(expected) - len(matched),
            "extra": len(found) - len(matched),
            "time_offsets": matched,
            "ground_truth_times": [round(t, 1) for t in expected],
            "predicted_times": [round(t, 1) for t in found],
        }
    expected_total = sum(r["ground_truth"] for r in result.values())
    found_total = sum(r["predicted"] for r in result.values())
    result["count_error"] = (
        round(abs(found_total - expected_total) / expected_total, 4) if expected_total else None
    )
    return result


def score_selection(
    chunks: Sequence[Chunk],
    selections: Sequence[FrameSelection],
    truth: Sequence[Sighting],
    *,
    motion_threshold: float = 0.03,
) -> dict:
    """Did chunks where an annotated person moves get VLM frames, and what was saved?

    A chunk has annotated activity when an annotated person is visible in it and their ground
    point moves at least ``motion_threshold`` (normalized) within it. A chunk without any
    annotated person may still hold unannotated people, so it is reported, not scored.
    """
    rows = []
    for chunk, selection in zip(chunks, selections, strict=True):
        inside = [s for s in truth if chunk.t_start <= s.t < chunk.t_end]
        moving = False
        for person in {s.person for s in inside}:
            xs = [s.x for s in inside if s.person == person]
            ys = [s.y for s in inside if s.person == person]
            if math.hypot(max(xs) - min(xs), max(ys) - min(ys)) >= motion_threshold:
                moving = True
        rows.append(
            {
                "chunk_id": chunk.chunk_id,
                "t_start": chunk.t_start,
                "t_end": chunk.t_end,
                "annotated": "moving" if moving else ("present" if inside else "none"),
                "status": selection.activity_status,
                "reasons": list(selection.activity_reasons),
                "vlm_frames": len(selection.vlm_frame_ids),
                "candidates": len(chunk.candidate_frame_ids),
            }
        )
    moving_rows = [r for r in rows if r["annotated"] == "moving"]
    covered = [r for r in moving_rows if r["vlm_frames"] > 0]
    empty_rows = [r for r in rows if r["annotated"] == "none"]
    return {
        "chunks": len(rows),
        "annotated_activity_chunks": len(moving_rows),
        "activity_recall": _ratio(len(covered), len(moving_rows)),
        "chunks_without_annotated_people": len(empty_rows),
        "static_share_without_annotated_people": _ratio(
            sum(1 for r in empty_rows if r["status"] == "static"), len(empty_rows)
        ),
        "vlm_frames": sum(r["vlm_frames"] for r in rows),
        "candidate_frames": sum(r["candidates"] for r in rows),
        "rows": rows,
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None
