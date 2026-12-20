"""Internal health snapshots, separate from the frozen processing contracts."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

HEALTH_KEY = "recallcam:services:telemetry"
HEALTH_TTL = 120


class ServiceCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Literal["postgres", "redis", "qdrant", "storage", "vlm", "llm"]
    status: Literal["healthy", "unhealthy", "not_checked"]
    message: str = Field(max_length=180)
    connected: bool | None = None
    loaded: bool | None = None
    phase: (
        Literal[
            "reachable",
            "disabled",
            "missing",
            "unloaded",
            "warming",
            "loaded",
            "ready",
            "deferred",
            "failed",
        ]
        | None
    ) = None
    warmed_at: datetime | None = None


class Resources(BaseModel):
    model_config = ConfigDict(extra="forbid")
    container_cpu_percent: float | None = Field(default=None, ge=0, le=100)
    container_memory_bytes: int | None = Field(default=None, ge=0)
    container_memory_limit_bytes: int | None = Field(default=None, gt=0)
    worker_rss_bytes: int | None = Field(default=None, ge=0)
    scratch_used_bytes: int | None = Field(default=None, ge=0)
    scratch_total_bytes: int | None = Field(default=None, gt=0)


class HealthSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    collected_at: datetime
    resources: Resources
    services: list[ServiceCheck] = Field(max_length=6)
