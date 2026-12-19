"""P08 → P09 handoff: where each tracked object was in each CV frame.

P01 ``Detection`` has no track reference and ``Track`` lists only frame IDs, so trajectories
for line crossings, zone occupancy and dwell (P09) travel as ``TrackObservation`` records.
This is an additive record that leaves the P01 schema unchanged; proposed for P01 adoption.
"""

from uuid import UUID

from pydantic import Field

from .common import FrameId, Timestamp, VideoRecord
from .perception import BoundingBox


class TrackObservation(VideoRecord):
    frame_id: FrameId
    detection_id: UUID
    track_id: int = Field(ge=0)
    t: float = Field(ge=0)
    t_abs: Timestamp
    bbox: BoundingBox
