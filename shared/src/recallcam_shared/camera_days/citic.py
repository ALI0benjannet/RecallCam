"""P05 presence annotations from the CITIC-MTMC ground truth.

CITIC-MTMC gives, for each capture, the floor position of every participant at 25 frames
per second (`capture<n>_gt.mot.txt`: frame, id, ..., x, y in metres), and, for each camera,
the floor area it sees (`map_config/Node<Camera>.json`, `visibility_polygon`). A person is
in a camera's view while their position lies inside that polygon. Each run becomes one
source annotation on the clip `capture<n>-<Camera>`, which `retime` then places on the
camera-day like a UCA sentence.

The positions come from waypoints on the floor, interpolated between them, so a run can
start or end about a second off and occlusions are not modelled. Participant numbers are
only valid within one capture: the same person may carry another number in the next one.

A track ends when the participant stops walking, not when they leave the view: in the
release, the first person back in the hall waits there, still visible, for up to 32 s after
their track ends. Runs are not extended to the clip end, because that person can also
leave the view first (docs/CITIC_Development_Footage.md lists the checked cases).
"""

import json
from pathlib import Path

from recallcam_shared.camera_days.timeline import CameraDayError, SourceAnnotation

CAMERAS = ("HallSeg", "HallWide", "PC", "PF", "Showroom")
GT_FRAME_RATE = 25.0  # the dataset's videos and ground truth share this fixed rate
MAX_GAP_SECONDS = 1.0  # shorter absences join two runs
MIN_RUN_SECONDS = 0.5  # shorter runs are dropped as boundary noise
DATASET = "citic-mtmc-gt"

Polygon = list[tuple[float, float]]


def inside(polygon: Polygon, x: float, y: float) -> bool:
    """Even-odd rule; a point on a horizontal edge counts once."""
    result = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            result = not result
    return result


def load_polygons(root: Path, cameras: tuple[str, ...] = CAMERAS) -> dict[str, Polygon]:
    polygons = {}
    for camera in cameras:
        path = root / "map_config" / f"Node{camera}.json"
        try:
            points = json.loads(path.read_text(encoding="utf-8"))["visibility_polygon"]
            polygon = [(float(x), float(y)) for x, y in points]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise CameraDayError(f"Cannot read the visibility polygon of {camera}.") from error
        if len(polygon) < 3:
            raise CameraDayError(f"The visibility polygon of {camera} has fewer than 3 points.")
        polygons[camera] = polygon
    return polygons


def load_tracks(path: Path) -> dict[int, list[tuple[float, float, float]]]:
    """Person -> [(seconds, x, y)] in time order. MOT frames are numbered from 1."""
    tracks: dict[int, list[tuple[float, float, float]]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise CameraDayError(f"Cannot read {path.name}.") from error
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        fields = line.split(",")
        try:
            frame, person = int(fields[0]), int(fields[1])
            x, y = float(fields[7]), float(fields[8])
        except (IndexError, ValueError) as error:
            raise CameraDayError(f"{path.name} line {number} is not a MOT row.") from error
        if frame < 1:
            raise CameraDayError(f"{path.name} line {number} has frame {frame}.")
        tracks.setdefault(person, []).append(((frame - 1) / GT_FRAME_RATE, x, y))
    for points in tracks.values():
        points.sort()
    return tracks


def runs(points: list[tuple[float, float, float]], polygon: Polygon) -> list[tuple[float, float]]:
    """Intervals with the position inside the polygon, joined over short gaps."""
    found: list[tuple[float, float]] = []
    start = last = None
    for t, x, y in points:
        if not inside(polygon, x, y):
            continue
        if start is None or t - last > MAX_GAP_SECONDS:
            if start is not None:
                found.append((start, last + 1 / GT_FRAME_RATE))
            start = t
        last = t
    if start is not None:
        found.append((start, last + 1 / GT_FRAME_RATE))
    return [(a, b) for a, b in found if b - a >= MIN_RUN_SECONDS]


def load_presence(root: Path, cameras: tuple[str, ...] = CAMERAS) -> list[SourceAnnotation]:
    """Presence runs for every `capture<n>_gt.mot.txt` under `root`, on `capture<n>-<Camera>`."""
    polygons = load_polygons(root, cameras)
    files = sorted(root.glob("capture*_gt.mot.txt"))
    if not files:
        raise CameraDayError("No capture<n>_gt.mot.txt file found.")
    out = []
    for path in files:
        capture = path.name.removesuffix("_gt.mot.txt")  # "capture1"
        tracks = load_tracks(path)
        for camera, polygon in polygons.items():
            for person, points in sorted(tracks.items()):
                for start, end in runs(points, polygon):
                    out.append(
                        SourceAnnotation(
                            f"{capture}-{camera}",
                            round(start, 3),
                            round(end, 3),
                            f"Ground truth: participant {person} of {capture} is in the "
                            f"{camera} camera's visible floor area.",
                        )
                    )
    return out
