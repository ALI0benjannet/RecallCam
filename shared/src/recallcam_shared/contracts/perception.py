"""M2 geometry, observations, tracks, attributes and structured events."""

from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, model_validator

from .common import (
    BaseRecord,
    ChunkId,
    Contract,
    FrameId,
    NonEmptyStr,
    TimeRange,
    Timestamp,
    VideoRecord,
    unique,
    validate_chunk_video,
)
from .enums import Colour, EventType, ObjectClass

UnitFloat = Annotated[float, Field(ge=0, le=1)]


class Point(Contract):
    x: UnitFloat
    y: UnitFloat


class BoundingBox(Point):
    width: Annotated[float, Field(gt=0, le=1)]
    height: Annotated[float, Field(gt=0, le=1)]

    @model_validator(mode="after")
    def inside_frame(self) -> Self:
        if self.x + self.width > 1.000000001 or self.y + self.height > 1.000000001:
            raise ValueError("Box must fit within the normalized frame.")
        return self


class CameraZone(Contract):
    zone_id: UUID
    name: NonEmptyStr
    polygon: list[Point] = Field(min_length=3)

    @model_validator(mode="after")
    def valid_polygon(self) -> Self:
        coordinates = [(p.x, p.y) for p in self.polygon]
        if len(set(coordinates)) != len(coordinates):
            raise ValueError("Polygon vertices must be unique.")
        area = sum(
            a[0] * b[1] - b[0] * a[1]
            for a, b in zip(coordinates, coordinates[1:] + coordinates[:1], strict=True)
        )
        if abs(area) < 1e-9:
            raise ValueError("Polygon must have positive area.")
        return self


class CameraLine(Contract):
    line_id: UUID
    name: NonEmptyStr
    start: Point
    end: Point
    entry_direction: Annotated[str, Field(pattern="^(negative_to_positive|positive_to_negative)$")]

    @model_validator(mode="after")
    def distinct_endpoints(self) -> Self:
        if self.start == self.end:
            raise ValueError("Line endpoints must differ.")
        return self


class CameraConfiguration(BaseRecord):
    camera_id: UUID
    configuration_id: UUID
    version: int = Field(ge=1)
    reference_frame_id: FrameId
    zones: list[CameraZone] = Field(default_factory=list)
    lines: list[CameraLine] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_geometry(self) -> Self:
        unique([z.zone_id for z in self.zones], "zones")
        unique([line.line_id for line in self.lines], "lines")
        return self


class Detection(VideoRecord):
    frame_id: FrameId
    detection_id: UUID
    object_class: ObjectClass = Field(alias="class")
    confidence: UnitFloat
    bbox: BoundingBox


class CarriedObject(Contract):
    track_id: int = Field(ge=0)
    object_class: ObjectClass = Field(alias="class")
    colour: Colour | None = None
    confidence: UnitFloat

    @model_validator(mode="after")
    def valid_carried_class(self) -> Self:
        if self.object_class not in (
            ObjectClass.BACKPACK,
            ObjectClass.HANDBAG,
            ObjectClass.SUITCASE,
        ):
            raise ValueError("Carried object must be a supported bag class.")
        return self


class TrackAttributes(Contract):
    upper_colour: Colour | None = None
    upper_colour_confidence: UnitFloat | None = None
    lower_colour: Colour | None = None
    lower_colour_confidence: UnitFloat | None = None
    colour: Colour | None = None
    colour_confidence: UnitFloat | None = None
    carried: list[CarriedObject] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_attributes(self) -> Self:
        for name in ("upper_colour", "lower_colour", "colour"):
            if (getattr(self, name) is None) != (getattr(self, f"{name}_confidence") is None):
                raise ValueError("Observed colours require a confidence and vice versa.")
        unique([item.track_id for item in self.carried], "carried")
        return self


class Track(VideoRecord, TimeRange):
    track_id: int = Field(ge=0)
    object_class: ObjectClass = Field(alias="class")
    confidence: UnitFloat
    attributes: TrackAttributes = Field(default_factory=TrackAttributes)
    observation_frame_ids: list[FrameId] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_associations(self) -> Self:
        if self.track_id in [o.track_id for o in self.attributes.carried]:
            raise ValueError("Track cannot carry itself.")
        unique(self.observation_frame_ids, "observation_frame_ids")
        return self


class Event(VideoRecord):
    event_id: UUID
    event_type: EventType
    track_id: int = Field(ge=0)
    t: float = Field(ge=0)
    t_abs: Timestamp
    t_end: float | None = Field(default=None, ge=0)
    t_end_abs: Timestamp | None = None
    confidence: UnitFloat
    chunk_ids: list[ChunkId] = Field(min_length=1)
    configuration_id: UUID
    line_id: UUID | None = None
    zone_id: UUID | None = None

    @model_validator(mode="after")
    def valid_event(self) -> Self:
        unique(self.chunk_ids, "chunk_ids")
        for chunk_id in self.chunk_ids:
            validate_chunk_video(chunk_id, self.video_id)
        if self.event_type in (EventType.ENTRY, EventType.EXIT) and self.line_id is None:
            raise ValueError("Entry and exit events require a configured line.")
        if self.event_type in (EventType.ZONE_ENTER, EventType.ZONE_EXIT) and self.zone_id is None:
            raise ValueError("Zone events require a configured zone.")
        if (self.t_end is None) != (self.t_end_abs is None):
            raise ValueError("Both event end timestamps must be supplied together.")
        if (
            self.event_type in (EventType.STOP, EventType.DWELL, EventType.LOITERING)
            and self.t_end is None
        ):
            raise ValueError("Duration events require an end timestamp.")
        if self.t_end is not None:
            TimeRange(
                t_start=self.t, t_end=self.t_end, t_start_abs=self.t_abs, t_end_abs=self.t_end_abs
            )
        return self
