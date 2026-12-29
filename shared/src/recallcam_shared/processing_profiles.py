"""Secret-free job snapshots around the unchanged P01 ProcessingConfig."""

import hashlib
import json
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from recallcam_shared.contracts.common import Contract, NonEmptyStr
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.inference.llm_router import LLMError, routes_from
from recallcam_shared.settings import Settings

FORMAT = "processing-snapshot/1"
CURRENT_SCENE_PROMPT = "caption.v5"
SCENE_PROMPTS = ("caption.v4", CURRENT_SCENE_PROMPT)
MAX_PROFILE_BYTES = 65536
PENDING = {
    "profile_missing": "Select a processing profile with complete model versions.",
    "camera_missing": "Configure camera lines and zones before resolving this job.",
    "vlm_missing": "Select the served VLM model in deployment settings.",
    "llm_missing": "Select the served LLM model in deployment settings.",
    "vlm_mismatch": "The profile VLM differs from the selected deployment model.",
    "llm_mismatch": "The profile LLM differs from the selected deployment model.",
    "placeholders": "Configure model IDs, versions and embedding spaces in the profile and env.",
}


class ProcessingProfileError(ValueError):
    pass


class RuntimePolicy(Contract):
    """Processing-affecting limits; addresses and credentials remain deployment-owned."""

    vlm_api_style: Literal["lmstudio-native", "openai-compatible"]
    vlm_timeout_seconds: float = Field(gt=0)
    vlm_max_retries: int = Field(ge=0, le=5)
    vlm_max_output_tokens: int = Field(ge=64, le=4096)
    vlm_max_frames: int = Field(ge=1, le=64)
    vlm_max_image_bytes: int = Field(ge=1024, le=16777216)
    llm_api_style: Literal["lmstudio-native", "openai-compatible"]
    llm_timeout_seconds: float = Field(gt=0)
    llm_max_retries: int = Field(ge=0, le=5)
    llm_max_output_tokens: int = Field(ge=64, le=32768)
    cv_device: Literal["auto", "cpu", "cuda", "mps"]
    embedding_device: Literal["auto", "cpu", "cuda", "mps"]
    indexing_concurrency: Literal[1]

    @classmethod
    def capture(cls, settings: Settings) -> Self:
        return cls.model_validate({name: getattr(settings, name) for name in cls.model_fields})

    def bind(self, deployment: Settings, config: ProcessingConfig) -> Settings:
        # Credentials/addresses can rotate without changing the captured processing policy.
        return deployment.model_copy(
            update=self.model_dump()
            | {"vlm_model_id": config.vlm_model.model_id, "llm_model_id": config.llm_model.model_id}
        )


class SelectedModels(Contract):
    vlm: str
    llm: str


def selected_llm_model(settings: Settings) -> str:
    """Resolve an unambiguous router model without making an HTTP request."""
    if settings.llm_model_id.strip():
        return settings.llm_model_id.strip()
    if settings.llm_router_enabled:
        try:
            models = {route.model_id for route in routes_from(settings)}
        except LLMError:
            return ""
        if len(models) == 1:
            return models.pop()
    return ""


def pending(
    profile: ProcessingConfig | None,
    camera: CameraConfiguration | None,
    selected: SelectedModels,
) -> list[str]:
    issues = []
    if profile is None:
        issues.append("profile_missing")
    if camera is None:
        issues.append("camera_missing")
    for name in ("vlm", "llm"):
        chosen = getattr(selected, name)
        if not chosen:
            issues.append(name + "_missing")
        elif profile is not None and chosen != getattr(profile, name + "_model").model_id:
            issues.append(name + "_mismatch")
    if profile is not None:
        models = (
            profile.cv_model,
            profile.tracker,
            profile.visual_embedding_model,
            profile.text_embedding_model,
            profile.vlm_model,
            profile.llm_model,
        )
        values = [profile.selection_policy_version] + [
            value for model in models for value in model.model_dump().values() if value
        ]
        if any(
            str(value).upper().startswith(("REPLACE_", "CHANGE_ME", "UNCONFIGURED", "TODO"))
            for value in values
        ):
            issues.append("placeholders")
    return issues


class SceneContext(Contract):
    version: int = Field(gt=0)
    description: NonEmptyStr = Field(max_length=2000)


class JobConfiguration(Contract):
    # Keep the serialized form and revision of pre-scene jobs byte-compatible.
    scene_reference: SceneContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    format_version: Literal["processing-snapshot/1"] = FORMAT
    profile_revision: NonEmptyStr | None
    processing_config: ProcessingConfig | None
    camera_configuration: CameraConfiguration | None
    runtime: RuntimePolicy
    selected_models: SelectedModels
    execution_ready: bool
    pending: list[str]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.processing_config:
            aware = self.processing_config.vlm_model.prompt_version in SCENE_PROMPTS
            if aware != (self.scene_reference is not None):
                raise ValueError("Scene context and caption prompt must agree.")
        expected = pending(self.processing_config, self.camera_configuration, self.selected_models)
        if self.pending != expected or self.execution_ready != (not expected):
            raise ValueError("Configuration readiness does not match its captured inputs.")
        if (self.profile_revision is None) != (self.processing_config is None):
            raise ValueError("Profile provenance is missing.")
        return self

    def revision(self) -> str:
        document = self.model_dump(mode="json")
        if document["processing_config"] is not None:
            document["processing_config"].pop("config_revision")
        return hashlib.sha256(
            json.dumps(document, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()


def load_profile(path: Path | None) -> ProcessingConfig | None:
    if path is None:
        return None

    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate field")
            result[key] = value
        return result

    try:
        with path.open("rb") as source:
            body = source.read(MAX_PROFILE_BYTES + 1)
        if len(body) > MAX_PROFILE_BYTES:
            raise ValueError("Profile limit exceeded")
        return ProcessingConfig.model_validate(json.loads(body, object_pairs_hook=unique))
    except (OSError, ValueError, TypeError):
        raise ProcessingProfileError(
            "The configured processing profile is unreadable or invalid."
        ) from None


def capture_configuration(
    settings: Settings,
    camera: CameraConfiguration | None,
    profile: ProcessingConfig | None,
    scene_reference: SceneContext | None = None,
) -> tuple[str, dict]:
    selected = SelectedModels(vlm=settings.vlm_model_id.strip(), llm=selected_llm_model(settings))
    if profile is not None:
        profile = resolve_http_models(profile, settings, selected)
        if scene_reference:
            model = profile.vlm_model.model_copy(update={"prompt_version": CURRENT_SCENE_PROMPT})
            profile = profile.model_copy(update={"vlm_model": model})
    issues = pending(profile, camera, selected)
    snapshot = JobConfiguration(
        scene_reference=scene_reference,
        profile_revision=profile.config_revision if profile else None,
        processing_config=profile,
        camera_configuration=camera,
        runtime=RuntimePolicy.capture(settings),
        selected_models=selected,
        execution_ready=not issues,
        pending=issues,
    )
    revision = snapshot.revision()
    if profile:
        snapshot.processing_config = profile.model_copy(
            update={"config_revision": revision}, deep=True
        )
    return revision, snapshot.model_dump(mode="json")


def resolve_http_models(
    profile: ProcessingConfig, settings: Settings, selected: SelectedModels
) -> ProcessingConfig:
    """Resolve explicit environment references before hashing an immutable job snapshot."""
    models = {}
    for role in ("vlm", "llm"):
        template = getattr(profile, role + "_model")
        values = template.model_dump()
        for field, environment, value in (
            ("model_id", role.upper() + "_MODEL_ID", getattr(selected, role)),
            (
                "model_version",
                role.upper() + "_MODEL_VERSION",
                getattr(settings, role + "_model_version"),
            ),
        ):
            reference = values[field]
            if reference == "env:" + environment:
                values[field] = value.strip() or "UNCONFIGURED_" + environment
            elif reference.startswith("env:"):
                raise ProcessingProfileError("Unsupported HTTP model configuration reference.")
        models[role + "_model"] = type(template).model_validate(values)
    return profile.model_copy(update=models)


def validate_configuration(document: dict, revision: str) -> JobConfiguration:
    snapshot = JobConfiguration.model_validate(document)
    if snapshot.revision() != revision or (
        snapshot.processing_config and snapshot.processing_config.config_revision != revision
    ):
        raise ValueError("Captured processing settings changed.")
    return snapshot


def configuration_summary(document: dict, revision: str) -> dict:
    try:
        snapshot = validate_configuration(document, revision)
        return {
            "configuration_ready": snapshot.execution_ready,
            "configuration_pending": [PENDING[name] for name in snapshot.pending],
            "configuration_profile": snapshot.profile_revision,
        }
    except (ValueError, TypeError, KeyError):
        return {
            "configuration_ready": False,
            "configuration_pending": [
                "This job needs an explicitly resolved processing configuration."
            ],
            "configuration_profile": None,
        }
