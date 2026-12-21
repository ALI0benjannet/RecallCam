"""CITIC-MTMC ground truth and camera geometry.

The dataset gives, for each annotated person and video frame (25 FPS, five synchronized
cameras), a floor position in metres on the building map (MOT15 CSV: ``frame, id, -1, -1,
-1, -1, -1, x, y, z``). There are no image boxes. Cameras with a full calibration
(``intr_mtx`` and ``R_t_mat``) project a floor point ``(x, y, 0)`` into the image, and each
camera's ``visibility_polygon`` gives the floor area it sees. Positions are interpolated
between floor waypoints, so they can lag or lead the person by a fraction of a second.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

VIDEO_FPS = 25.0

# Clothing of the two annotated people, read on HallWide crops of every capture (21 Dec
# 2026). The same two people appear in all captures; capture 3 swaps their GT IDs.
# A dark charcoal T-shirt reads as black or grey; jeans and black trousers are strict.
OUTFITS: dict[str, dict[str, frozenset[str]]] = {
    "all-black": {"upper": frozenset({"black"}), "lower": frozenset({"black"})},
    "print-and-jeans": {"upper": frozenset({"black", "grey"}), "lower": frozenset({"blue"})},
}
CAPTURE_OUTFITS: dict[int, dict[int, str]] = {
    1: {1: "all-black", 2: "print-and-jeans"},
    2: {1: "all-black", 2: "print-and-jeans"},
    3: {1: "print-and-jeans", 2: "all-black"},
}


def capture_outfits(capture: int) -> dict[int, dict[str, frozenset[str]]]:
    """Accepted colours per region for each GT person of a capture."""
    return {person: OUTFITS[name] for person, name in CAPTURE_OUTFITS[capture].items()}


@dataclass(frozen=True)
class GroundTruthPoint:
    frame: int
    person: int
    x: float
    y: float

    @property
    def t(self) -> float:
        return self.frame / VIDEO_FPS


def load_ground_truth(path: Path) -> list[GroundTruthPoint]:
    points = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split(",")
        if len(fields) < 9:
            raise ValueError(f"{path}:{number}: expected a MOT15 row with a floor position.")
        points.append(
            GroundTruthPoint(int(fields[0]), int(fields[1]), float(fields[7]), float(fields[8]))
        )
    return sorted(points, key=lambda p: (p.frame, p.person))


def point_in_polygon(x: float, y: float, polygon: Sequence[tuple[float, float]]) -> bool:
    inside = False
    for index, (x1, y1) in enumerate(polygon):
        x2, y2 = polygon[(index + 1) % len(polygon)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


@dataclass(frozen=True)
class CameraModel:
    name: str
    width: int
    height: int
    intrinsics: tuple[tuple[float, ...], ...]  # 3 x 3
    extrinsics: tuple[tuple[float, ...], ...]  # 3 x 4, map → camera
    visibility: tuple[tuple[float, float], ...]

    @classmethod
    def load(cls, path: Path) -> CameraModel:
        node = json.loads(Path(path).read_text(encoding="utf-8"))
        calibration = node.get("calibration", {})
        if "intr_mtx" not in calibration or "R_t_mat" not in calibration:
            raise ValueError(
                f"Camera {node.get('name')} has no full calibration (intr_mtx, R_t_mat)."
            )
        if calibration.get("distortion"):
            raise ValueError(
                f"Camera {node.get('name')} needs lens distortion, which is unsupported."
            )
        return cls(
            name=node["name"],
            width=int(node["image"]["width"]),
            height=int(node["image"]["height"]),
            intrinsics=_matrix(calibration["intr_mtx"], 3, 3),
            extrinsics=_matrix(calibration["R_t_mat"], 3, 4),
            visibility=tuple((float(x), float(y)) for x, y in node["visibility_polygon"]),
        )

    def project(self, x: float, y: float, z: float = 0.0) -> tuple[float, float] | None:
        """Normalized image position of a map point, or None behind the camera or off-image."""
        point = (x, y, z, 1.0)
        camera = [sum(row[i] * point[i] for i in range(4)) for row in self.extrinsics]
        if camera[2] <= 1e-9:
            return None
        k = self.intrinsics
        u = (k[0][0] * camera[0] + k[0][1] * camera[1] + k[0][2] * camera[2]) / camera[2]
        v = (k[1][1] * camera[1] + k[1][2] * camera[2]) / camera[2]
        u, v = u / self.width, v / self.height
        if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
            return None
        return u, v

    def sees(self, x: float, y: float) -> tuple[float, float] | None:
        """Image position of a floor point inside the camera's visible floor area."""
        if not point_in_polygon(x, y, self.visibility):
            return None
        return self.project(x, y)


def _matrix(
    values: Iterable[Iterable[float]], rows: int, columns: int
) -> tuple[tuple[float, ...], ...]:
    matrix = tuple(tuple(float(v) for v in row) for row in values)
    if len(matrix) != rows or any(len(row) != columns for row in matrix):
        raise ValueError(f"Expected a {rows} x {columns} matrix.")
    return matrix
