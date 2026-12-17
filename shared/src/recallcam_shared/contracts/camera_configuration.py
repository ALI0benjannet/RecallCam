"""Camera line/zone editing and geometry helpers (task P07).

Stored versions use the P01 records ``CameraLine``, ``CameraZone`` and ``CameraConfiguration``
from ``contracts.perception`` unchanged. This module adds the editor's stricter input rules,
the application read model and the shared geometry conventions that perception (P09) must use.

Coordinates are normalized to the reference frame: x left→right and y top→bottom, both 0–1.
They stay valid for any resolution of the same fixed viewpoint; a moved or re-aimed camera
needs a new version.

Line sides (P01 ``entry_direction``): take the cross product of ``end - start`` and
``point - start`` in image coordinates. A positive value is the **positive** side, which is on
the right when walking from ``start`` to ``end`` as drawn on screen (y grows downward); a
negative value is the **negative** side. ``negative_to_positive`` means a track moving from the
negative to the positive side is an entry and the reverse crossing is an exit.
"""

from datetime import datetime
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from recallcam_shared.contracts.perception import (
    CameraConfiguration,
    CameraLine,
    CameraZone,
    Point,
)

MAX_LINES = 20
MAX_ZONES = 20
MAX_ZONE_POINTS = 32
MAX_NAME_LENGTH = 80
MIN_LINE_LENGTH = 0.02
MIN_ZONE_AREA = 0.0005
PRODUCER_VERSION = "recallcam-app/0.1.0"

LineSide = Literal["negative", "positive"]
EntryDirection = Literal["negative_to_positive", "positive_to_negative"]
Crossing = Literal["entry", "exit"]


def _cross(origin: Point, a: Point, b: Point) -> float:
    return (a.x - origin.x) * (b.y - origin.y) - (a.y - origin.y) * (b.x - origin.x)


def line_side(start: Point, end: Point, point: Point) -> LineSide | None:
    """Side of the directed line on which ``point`` lies; ``None`` exactly on the line."""
    value = _cross(start, end, point)
    if abs(value) < 1e-12:
        return None
    return "positive" if value > 0 else "negative"


def _segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    return _cross(c, d, a) * _cross(c, d, b) < 0 and _cross(a, b, c) * _cross(a, b, d) < 0


def crossing(line: CameraLine, before: Point, after: Point) -> Crossing | None:
    """Classify movement from ``before`` to ``after`` across the line segment itself.

    Movement that passes beside the segment's ends, or only touches it, is not a crossing.
    """
    if not _segments_intersect(before, after, line.start, line.end):
        return None
    moved_to = line_side(line.start, line.end, after)
    entry_side = "positive" if line.entry_direction == "negative_to_positive" else "negative"
    return "entry" if moved_to == entry_side else "exit"


def polygon_area(points: list[Point]) -> float:
    total = 0.0
    for index, point in enumerate(points):
        following = points[(index + 1) % len(points)]
        total += point.x * following.y - following.x * point.y
    return abs(total) / 2


def point_in_zone(zone: CameraZone, point: Point) -> bool:
    """Even-odd ray casting; a point exactly on an edge may fall on either side."""
    inside = False
    polygon = zone.polygon
    for index, current in enumerate(polygon):
        previous = polygon[index - 1]
        if (current.y > point.y) != (previous.y > point.y):
            crossing_x = previous.x + (point.y - previous.y) * (current.x - previous.x) / (
                current.y - previous.y
            )
            if point.x < crossing_x:
                inside = not inside
    return inside


def zone_problem(polygon: list[Point]) -> str | None:
    if len(polygon) > MAX_ZONE_POINTS:
        return f"can have at most {MAX_ZONE_POINTS} points"
    count = len(polygon)
    for i in range(count):
        for j in range(i + 1, count):
            # Adjacent edges share a vertex and cannot cross.
            if j == i + 1 or (i == 0 and j == count - 1):
                continue
            if _segments_intersect(
                polygon[i], polygon[(i + 1) % count], polygon[j], polygon[(j + 1) % count]
            ):
                return "has edges that cross each other"
    # Checked after crossings: a symmetric bow tie also has a near-zero signed area.
    if polygon_area(polygon) < MIN_ZONE_AREA:
        return "is too small or its points are aligned"
    return None


def reference_frame_id(video_id: UUID) -> UUID:
    """Stable P01 ``reference_frame_id`` for a recording's thumbnail reference frame.

    P06 does not yet produce frame records; until it does, the editor's reference frame is the
    recording thumbnail and is identified deterministically from the recording.
    """
    return uuid5(NAMESPACE_URL, f"recallcam:video:{video_id}:reference-thumbnail")


class CameraConfigurationCreate(BaseModel):
    """Saves a new immutable version.

    ``base_version`` is the version the editor started from (0 when the camera has none) and
    protects against silently overwriting a concurrent change.
    """

    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(ge=0)
    reference_video_id: UUID
    lines: list[CameraLine] = Field(default_factory=list, max_length=MAX_LINES)
    zones: list[CameraZone] = Field(default_factory=list, max_length=MAX_ZONES)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def editor_rules(self) -> "CameraConfigurationCreate":
        for line in self.lines:
            length = ((line.end.x - line.start.x) ** 2 + (line.end.y - line.start.y) ** 2) ** 0.5
            if length < MIN_LINE_LENGTH:
                raise ValueError(f"Line '{line.name}' is too short to detect crossings reliably.")
        for zone in self.zones:
            problem = zone_problem(zone.polygon)
            if problem:
                raise ValueError(f"Zone '{zone.name}' {problem}.")
        items = [*self.lines, *self.zones]
        if any(len(item.name) > MAX_NAME_LENGTH for item in items):
            raise ValueError(f"Names can have at most {MAX_NAME_LENGTH} characters.")
        ids = [line.line_id for line in self.lines] + [zone.zone_id for zone in self.zones]
        if len(ids) != len(set(ids)):
            raise ValueError("Each line and zone needs a unique identifier.")
        names = [item.name.casefold() for item in items]
        if len(names) != len(set(names)):
            raise ValueError("Each line and zone needs a unique name.")
        return self


class CameraConfigurationRead(BaseModel):
    """Application view: the P01 record plus editor provenance."""

    configuration: CameraConfiguration
    reference_video_id: UUID | None
    reference_width: int
    reference_height: int
    note: str | None
    created_by: UUID | None
    created_by_name: str
    created_at: datetime
    reference_thumbnail_url: str | None = None


class CameraConfigurationCurrent(BaseModel):
    current: CameraConfigurationRead | None


class CameraConfigurationPage(BaseModel):
    items: list[CameraConfigurationRead]
    total: int
    page: int
    page_size: int
