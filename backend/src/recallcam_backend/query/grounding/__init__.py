"""Temporal grounding: shared metrics (R06/R07/R16), the R06 baseline and the R07 adapter."""

from recallcam_backend.query.grounding.baseline import (
    BaselineGrounder,
    BaselineParams,
    FrameSample,
    FrameSamples,
    GroundingInputError,
)
from recallcam_backend.query.grounding.metrics import (
    GroundingExample,
    Prediction,
    average_precision,
    evaluate,
    iou,
)
from recallcam_backend.query.grounding.trained import (
    GroundingRequest,
    MomentPrediction,
    MomentPredictor,
    TrainedGrounder,
)

__all__ = [
    "BaselineGrounder",
    "BaselineParams",
    "FrameSample",
    "FrameSamples",
    "GroundingExample",
    "GroundingInputError",
    "GroundingRequest",
    "MomentPrediction",
    "MomentPredictor",
    "Prediction",
    "TrainedGrounder",
    "average_precision",
    "evaluate",
    "iou",
]
