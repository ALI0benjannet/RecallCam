"""Activity and redundancy handoff preserving independent frame selections."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .common import ChunkId, FrameId, VideoRecord, unique, validate_chunk_video


class FrameSelection(VideoRecord):
    chunk_id: ChunkId
    activity_status: Literal["active", "static", "uncertain"]
    activity_reasons: list[
        Literal[
            "new_track",
            "line_crossing",
            "zone_change",
            "motion",
            "object_change",
            "scene_change",
            "fallback_check",
            "dwell",
        ]
    ] = Field(default_factory=list)
    visual_frame_ids: list[FrameId] = Field(min_length=1)
    vlm_frame_ids: list[FrameId] = Field(default_factory=list)
    event_ids: list[UUID] = Field(default_factory=list)
    redundant_frames_removed: int = Field(default=0, ge=0)
    caption_skip_reason: Literal["unchanged_scene", "equivalent_view"] | None = None
    reused_caption_id: UUID | None = None

    @model_validator(mode="after")
    def valid_selection(self) -> Self:
        validate_chunk_video(self.chunk_id, self.video_id)
        for name in ("visual_frame_ids", "vlm_frame_ids", "event_ids", "activity_reasons"):
            unique(getattr(self, name), name)
        if self.vlm_frame_ids and (self.caption_skip_reason or self.reused_caption_id):
            raise ValueError("Generated caption selection cannot also be skipped or reused.")
        if not self.vlm_frame_ids and not self.caption_skip_reason:
            raise ValueError("Empty VLM selection needs an explicit skip reason.")
        if self.activity_status in ("active", "uncertain") and not self.vlm_frame_ids:
            if not self.reused_caption_id:
                raise ValueError(
                    "Active or uncertain chunks require VLM frames or explicit caption reuse."
                )
        return self
