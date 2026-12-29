"""Sequential stage boundary. Only a registered producer may advance its stage."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.processing_profiles import SceneContext
from recallcam_shared.settings import Settings


class BatchWriter(Protocol):
    """A stage resumes after its last committed batch. Use stable output IDs on replay."""

    checkpoint: Checkpoint | None

    @property
    def settings(self) -> ProcessingConfig: ...

    @property
    def camera(self) -> CameraConfiguration: ...

    @property
    def scene_reference(self) -> SceneContext | None: ...

    def execution_settings(self, deployment: Settings) -> Settings: ...

    def register_index_targets(self) -> None: ...

    def artifact_write(self, action: Callable[[], None]) -> None: ...

    def index_write(self, collection: str, action: Callable[[], None]) -> None: ...

    def save(
        self,
        batch_index: int,
        manifest: StorageReference,
        *,
        processed: int,
        total: int | None,
        unit: str,
        persist: Callable[[Session], None] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class Stage:
    name: StageName
    run: Callable[[JobContext, BatchWriter], IndexValidationResult | None] | None


# Inert order template for isolated callers. The production consumer uses
# processing_runtime.configured_stages(factory, storage, settings), never this template.
# An absent handler leaves an unconfigured consumer waiting without consuming a retry.
STAGES = tuple(Stage(name, None) for name in StageName)


class CheckpointStore(Protocol):
    def is_complete(self, context: JobContext, stage: StageName) -> bool: ...

    def started(self, context: JobContext, stage: StageName) -> BatchWriter: ...

    def completed(
        self, context: JobContext, stage: StageName, result: IndexValidationResult | None
    ) -> None: ...

    def failed(self, context: JobContext, stage: StageName, error: Exception) -> None: ...


def run_pipeline(
    context: JobContext,
    checkpoints: CheckpointStore,
    stages: Sequence[Stage] = STAGES,
) -> None:
    for stage in stages:
        try:
            if checkpoints.is_complete(context, stage.name):
                continue
            if stage.run is None:
                raise NotImplementedError(f"{stage.name} stage is not implemented.")
            writer = checkpoints.started(context, stage.name)
            result = stage.run(context, writer)
            checkpoints.completed(context, stage.name, result)
        except Exception as error:
            checkpoints.failed(context, stage.name, error)
            raise
