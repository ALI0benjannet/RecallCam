"""Production stage assembly; constructing the registry performs no model inference."""

import gc
import logging
import sys
from functools import wraps

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.settings import Settings
from recallcam_worker.caption_sources import CaptionStorage
from recallcam_worker.index_sources import (
    configured_finalize_stage,
    configured_summary_stage,
    configured_text_stage,
    configured_visual_stage,
)
from recallcam_worker.pipeline import Stage
from recallcam_worker.stages.captions import configured_caption_stage
from recallcam_worker.stages.perception import configured_perception_stage
from recallcam_worker.stages.prepare import configured_prepare_stage


def _scoped(name: StageName, handler):
    """Factories keep models local to one invocation; collect cycles between stages."""

    @wraps(handler)
    def run(context, writer):
        logging.info("Indexing job %s: starting %s.", context.job_id, name.value)
        try:
            result = handler(context, writer)
            logging.info("Indexing job %s: outputs saved for %s.", context.job_id, name.value)
            return result
        finally:
            # Torch is optional outside the worker. Do not import/load it at startup.
            gc.collect()
            torch = sys.modules.get("torch")
            if torch is not None:
                try:
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    mps = getattr(torch, "mps", None)
                    backend = getattr(torch.backends, "mps", None)
                    if mps is not None and backend is not None and backend.is_available():
                        mps.empty_cache()
                except RuntimeError:
                    logging.warning("Device cache release unavailable after %s.", name.value)

    return run


def configured_stages(
    factory: sessionmaker, storage: CaptionStorage, settings: Settings
) -> tuple[Stage, ...]:
    """Each handler binds captured settings only after P03 admits its job."""
    handlers = (
        (StageName.PREPARE, configured_prepare_stage),
        (StageName.PERCEPTION, configured_perception_stage),
        (StageName.VISUAL_EMBEDDINGS, configured_visual_stage),
        (StageName.CAPTIONS, configured_caption_stage),
        (StageName.SUMMARIES, configured_summary_stage),
        (StageName.TEXT_EMBEDDINGS, configured_text_stage),
        (StageName.FINALIZE, configured_finalize_stage),
    )
    return tuple(
        Stage(name, _scoped(name, configure(factory, storage, settings)))
        for name, configure in handlers
    )
