"""Configuration loaded from environment variables or an optional local .env."""

from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_LLM_ROUTES = 5


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: SecretStr = SecretStr("postgresql://localhost/recallcam")
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:6333")
    qdrant_api_key: SecretStr = SecretStr("")
    storage_backend: Literal["s3", "filesystem"] = "s3"
    s3_endpoint_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:9000")
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    s3_bucket: str = Field(default="recallcam", min_length=3)
    s3_region: str = "us-east-1"
    # Used only when signing links for browsers; never rewrite an already signed URL.
    s3_public_endpoint_url: AnyHttpUrl = AnyHttpUrl("http://localhost:9000")
    media_url_ttl_seconds: int = Field(default=300, ge=30, le=900)
    upload_max_bytes: int = Field(default=10 * 1024**3, ge=1, le=100 * 1024**3)
    upload_timeout_seconds: int = Field(default=3600, ge=60, le=86400)
    media_probe_timeout_seconds: int = Field(default=30, ge=5, le=120)
    media_preview_timeout_seconds: int = Field(default=20, ge=5, le=120)
    playback_conversion_timeout_seconds: int = Field(default=7200, ge=60, le=86400)
    playback_conversion_threads: int = Field(default=2, ge=1, le=16)
    playback_conversion_max_bytes: int = Field(default=20 * 1024**3, ge=1024**2, le=200 * 1024**3)
    retention_sweep_interval_seconds: int = Field(default=60, ge=15, le=86400)
    standing_queries_enabled: bool = False
    standing_query_interval_seconds: int = Field(default=10, ge=2, le=300)
    standing_query_prompt_path: Path = Path("configs/prompts/standing_query.v1.md")
    app_public_url: AnyHttpUrl = AnyHttpUrl("http://localhost:3000")
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "ssl"] = "starttls"
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from_email: str = ""
    smtp_timeout_seconds: float = Field(default=15, ge=1, le=60)
    ffprobe_binary: str = "ffprobe"
    ffmpeg_binary: str = "ffmpeg"
    data_dir: Path = Path("data")
    health_collection_interval_seconds: int = Field(default=10, ge=5, le=30)
    health_model_probes_enabled: bool = False
    model_health_probe_timeout_seconds: float = Field(default=30, ge=1, le=120)
    scene_reference_external_provider_approved: bool = False
    vlm_startup_warmup_enabled: bool = False
    vlm_warmup_timeout_seconds: float = Field(default=180, ge=1, le=600)
    vlm_warmup_retry_seconds: int = Field(default=30, ge=10, le=600)
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # No development signing key is built in. Authentication fails closed until configured.
    jwt_signing_key: SecretStr = SecretStr("")
    jwt_issuer: str = Field(default="recallcam", min_length=1)
    jwt_audience: str = Field(default="recallcam-api", min_length=1)
    jwt_access_token_minutes: int = Field(default=60, ge=1, le=1440)

    vlm_api_style: Literal["lmstudio-native", "openai-compatible"] = "openai-compatible"
    vlm_base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:1234/v1")
    vlm_model_id: str = ""
    vlm_model_version: str = ""
    vlm_api_key: SecretStr = SecretStr("")
    vlm_timeout_seconds: float = Field(default=180, gt=0)
    # Per-request limits, independent of the upstream frame-selection policy.
    vlm_max_retries: int = Field(default=2, ge=0, le=5)
    vlm_max_output_tokens: int = Field(default=512, ge=64, le=4096)
    vlm_max_frames: int = Field(default=8, ge=1, le=64)
    vlm_max_image_bytes: int = Field(default=2_097_152, ge=1024, le=16_777_216)
    inspection_max_original_bytes: int = Field(default=512 * 1024**2, ge=1024, le=100 * 1024**3)
    inspection_max_edge: int = Field(default=480, ge=64, le=1920)

    llm_api_style: Literal["lmstudio-native", "openai-compatible"] = "openai-compatible"
    llm_base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:1234/v1")
    llm_model_id: str = ""
    llm_model_version: str = ""
    llm_api_key: SecretStr = SecretStr("")
    # Ordered, comma-separated keys for one endpoint; empty: LLM_API_KEY. See LLM_Router.md.
    llm_api_keys: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=120, gt=0)  # one call, retries included
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_max_output_tokens: int = Field(default=2048, ge=64, le=32768)
    # Online query adapters do not load encoder/model weights in the API process.
    query_timezone: str = "UTC"
    query_service_timeout_seconds: float = Field(default=15, gt=0, le=120)
    # First dense query waits up to this long while an encoder service loads its model.
    query_encoder_warmup_timeout_seconds: float = Field(default=120, ge=0, le=300)
    query_text_embedding_base_url: AnyHttpUrl | None = None
    query_text_embedding_api_key: SecretStr = SecretStr("")
    query_text_embedding_model_id: str = ""
    query_text_embedding_model_version: str = ""
    query_text_embedding_space: str = ""
    query_text_embedding_dimensions: int = Field(default=768, ge=1)
    query_text_embedding_prefix: str = "query: "
    query_caption_collection: str = ""
    query_summary_collection: str = ""
    query_visual_embedding_base_url: AnyHttpUrl | None = None
    query_visual_embedding_api_key: SecretStr = SecretStr("")
    query_visual_embedding_model_id: str = ""
    query_visual_embedding_model_version: str = ""
    query_visual_embedding_space: str = ""
    query_visual_embedding_dimensions: int = Field(default=768, ge=1)
    query_visual_collection: str = ""
    query_grounding_base_url: AnyHttpUrl | None = None
    query_grounding_api_key: SecretStr = SecretStr("")
    query_grounding_profile_path: Path = Path("configs/processing.baseline.json")
    query_grounding_device: Literal["auto", "cpu", "cuda", "mps"] = "cpu"
    query_grounding_threads: int = Field(default=2, ge=1, le=16)
    query_grounding_offline: bool = True
    query_grounding_fps: float = Field(default=1, ge=0.2, le=2)
    query_grounding_max_frames: int = Field(default=150, ge=2, le=150)
    query_grounding_max_window_seconds: float = Field(default=150, gt=0, le=150)
    query_grounding_max_edge: int = Field(default=256, ge=64, le=512)
    query_grounding_timeout_seconds: float = Field(default=45, gt=0, le=120)
    query_grounding_external_provider_approved: bool = False

    # R08 router (off by default): authorized credentials grouped by quota project.
    # See docs/LLM_Router.md.
    llm_router_enabled: bool = False
    llm_external_provider_approved: bool = False  # team approval to send query data out
    llm_router_max_switches: int = Field(default=2, ge=0, le=MAX_LLM_ROUTES - 1)
    llm_router_cooldown_seconds: float = Field(default=60, gt=0, le=3600)  # 429 without delay
    llm_quota_timezone: str = "UTC"
    llm_route_1_project: str = ""
    llm_route_1_api_key: SecretStr = SecretStr("")
    llm_route_1_base_url: AnyHttpUrl | None = None  # default: LLM_BASE_URL
    llm_route_1_model_id: str = ""  # default: LLM_MODEL_ID
    llm_route_2_project: str = ""
    llm_route_2_api_key: SecretStr = SecretStr("")
    llm_route_2_base_url: AnyHttpUrl | None = None  # default: LLM_BASE_URL
    llm_route_2_model_id: str = ""  # default: LLM_MODEL_ID
    llm_route_3_project: str = ""
    llm_route_3_api_key: SecretStr = SecretStr("")
    llm_route_3_base_url: AnyHttpUrl | None = None  # default: LLM_BASE_URL
    llm_route_3_model_id: str = ""  # default: LLM_MODEL_ID
    llm_route_4_project: str = ""
    llm_route_4_api_key: SecretStr = SecretStr("")
    llm_route_4_base_url: AnyHttpUrl | None = None  # default: LLM_BASE_URL
    llm_route_4_model_id: str = ""  # default: LLM_MODEL_ID
    llm_route_5_project: str = ""
    llm_route_5_api_key: SecretStr = SecretStr("")
    llm_route_5_base_url: AnyHttpUrl | None = None  # default: LLM_BASE_URL
    llm_route_5_model_id: str = ""  # default: LLM_MODEL_ID
    query_max_tool_calls: int = Field(default=6, ge=0, le=20)
    query_embedding_role: Literal["text", "visual"] = "text"
    query_embedding_profile_path: Path = Path("configs/processing.baseline.json")
    query_embedding_device: Literal["auto", "cpu", "cuda", "mps"] = "cpu"
    query_embedding_threads: int = Field(default=2, ge=1, le=16)
    query_embedding_offline: bool = True
    query_deadline_seconds: float = Field(default=60, gt=0, le=600)
    # R08 answering agent only. Blank: the field is not sent, some providers refuse it.
    query_reasoning_effort: Literal["", "minimal", "low", "medium", "high"] = ""
    cv_device: Literal["auto", "cpu", "cuda", "mps"] = "auto"
    # P08 detector weights: `cv_model.model_id` names a file here, pinned by SHA-256.
    cv_weights_dir: Path = Path("models/cv")
    embedding_device: Literal["auto", "cpu", "cuda", "mps"] = "auto"
    indexing_concurrency: Literal[1] = 1
    processing_config_path: Path | None = None
    processing_metrics_interval_seconds: float = Field(default=5, ge=1, le=60)
    index_cleanup_interval_seconds: int = Field(default=10, ge=1, le=300)

    @field_validator(
        "query_text_embedding_base_url",
        "query_visual_embedding_base_url",
        "query_grounding_base_url",
        *(f"llm_route_{n}_base_url" for n in range(1, MAX_LLM_ROUTES + 1)),
        mode="before",
    )
    @classmethod
    def empty_route_url(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("processing_config_path", mode="before")
    @classmethod
    def empty_profile_path(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("llm_quota_timezone")
    @classmethod
    def valid_quota_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Configure a valid LLM_QUOTA_TIMEZONE.") from None
        return value

    @field_validator("indexing_concurrency", mode="before")
    @classmethod
    def parse_indexing_concurrency(cls, value: object) -> object:
        # Environment variables are strings; retain the single-job invariant without truncation.
        if value == "1":
            return 1
        if type(value) is not int or value != 1:
            raise ValueError("INDEXING_CONCURRENCY must be exactly 1.")
        return value
