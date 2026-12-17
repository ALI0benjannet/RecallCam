"""Secret-free effective configuration snapshots. Service credentials live in settings."""

from typing import Self

from pydantic import ConfigDict, Field, model_validator

from .common import BaseRecord, Contract, NonEmptyStr


class ModelSettings(Contract):
    model_config = ConfigDict(frozen=True)
    model_id: NonEmptyStr
    model_version: NonEmptyStr
    prompt_version: NonEmptyStr | None = None
    embedding_space: NonEmptyStr | None = None
    dimensions: int | None = Field(default=None, gt=0)


class ProcessingConfig(BaseRecord):
    model_config = ConfigDict(frozen=True)
    config_revision: NonEmptyStr
    cv_fps: float = Field(default=5, ge=5, le=10)
    chunk_duration_seconds: float = Field(default=10, gt=0)
    chunk_overlap_seconds: float = Field(default=2, ge=0)
    candidate_keyframe_interval_seconds: float = Field(default=2, gt=0)
    activity_selection: bool = True
    redundancy_filtering: bool = True
    selection_policy_version: NonEmptyStr
    cv_model: ModelSettings
    tracker: ModelSettings
    visual_embedding_model: ModelSettings
    text_embedding_model: ModelSettings
    vlm_model: ModelSettings
    llm_model: ModelSettings
    batch_size: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def valid_config(self) -> Self:
        if self.chunk_overlap_seconds >= self.chunk_duration_seconds:
            raise ValueError("Chunk overlap must be smaller than duration.")
        for model in (self.visual_embedding_model, self.text_embedding_model):
            if not model.embedding_space or not model.dimensions:
                raise ValueError("Embedding models require a space and dimension.")
        for model in (self.vlm_model, self.llm_model):
            if not model.prompt_version:
                raise ValueError("Caption and summary models require a versioned prompt.")
        return self
