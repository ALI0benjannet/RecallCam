"""Internal P11 persistence envelope. The frozen P01 records inside remain unchanged."""

from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field, model_validator

from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.common import Contract
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.contracts.selection import FrameSelection


class CaptionOutput(Contract):
    format_version: Literal["p11-output/1"] = "p11-output/1"
    producer_version: Literal["p11-stage/1.0"] = "p11-stage/1.0"
    job_id: UUID
    config_revision: str = Field(min_length=1)
    plan_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    batch_index: int = Field(ge=0)
    batch_count: int = Field(gt=0)
    model: ModelSettings
    chunk: Chunk
    selection: FrameSelection
    caption: Caption | None

    @model_validator(mode="after")
    def consistent_output(self) -> Self:
        c, s, result = self.chunk, self.selection, self.caption
        scope = (c.video_id, c.camera_id, c.index_revision_id, c.chunk_id)
        if (
            c.boundary_status != "final"
            or scope != (s.video_id, s.camera_id, s.index_revision_id, s.chunk_id)
            or self.batch_index != c.chunk_index
            or self.batch_index >= self.batch_count
            or not set(s.visual_frame_ids + s.vlm_frame_ids) <= set(c.candidate_frame_ids)
        ):
            raise ValueError("Caption coverage requires matching final chunk and selection.")
        if result is None:
            if s.vlm_frame_ids or not s.caption_skip_reason or s.reused_caption_id:
                raise ValueError("Missing caption requires an explicit static skip.")
        elif (
            scope != (result.video_id, result.camera_id, result.index_revision_id, result.chunk_id)
            or (result.t_start, result.t_end, result.t_start_abs, result.t_end_abs)
            != (c.t_start, c.t_end, c.t_start_abs, c.t_end_abs)
            or set(result.source_frame_ids) != set(s.vlm_frame_ids)
            or not set(result.supporting_event_ids) <= set(s.event_ids)
            or (result.model, result.model_version, result.prompt_version)
            != (self.model.model_id, self.model.model_version, self.model.prompt_version)
            or result.generation_method != "generated"
            or result.caption_id != uuid5(NAMESPACE_URL, "recallcam:caption:" + self.input_key)
        ):
            raise ValueError("Caption evidence or captured model does not match its inputs.")
        return self
