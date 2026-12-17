"""Temporal grounding: shared metrics (R06/R07/R16) and the R07 trained-model adapter."""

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
    "GroundingExample",
    "GroundingRequest",
    "MomentPrediction",
    "MomentPredictor",
    "Prediction",
    "TrainedGrounder",
    "average_precision",
    "evaluate",
    "iou",
]
