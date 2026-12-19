"""YOLO adapter for the P08 `Detector` interface (Ultralytics runtime).

Needs the optional `perception` extra (Ultralytics, which brings NumPy and OpenCV) and a
local weights file. Ultralytics is AGPL-3.0: confirm the licence fits the project's use
before deploying it; any detector implementing `Detector` can replace this adapter.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from recallcam_shared.contracts.enums import ObjectClass
from recallcam_worker.perception import PerceptionError, RawDetection
from recallcam_worker.preparation import CVFrame

# COCO class index → P01 object class. Buses and trucks count as vehicles ("car") because
# P01's vocabulary has a single four-wheeled vehicle class.
COCO_CLASSES: dict[int, ObjectClass] = {
    0: ObjectClass.PERSON,
    1: ObjectClass.BICYCLE,
    2: ObjectClass.CAR,
    3: ObjectClass.MOTORCYCLE,
    5: ObjectClass.CAR,
    7: ObjectClass.CAR,
    24: ObjectClass.BACKPACK,
    26: ObjectClass.HANDBAG,
    28: ObjectClass.SUITCASE,
}


def resolve_device(preference: str) -> str:
    import torch

    if preference == "auto":
        if torch.cuda.is_available():
            return "cuda:0"
        mps = getattr(torch.backends, "mps", None)
        return "mps" if mps is not None and mps.is_available() else "cpu"
    if preference == "cuda" and not torch.cuda.is_available():
        raise PerceptionError("CV_DEVICE is cuda but no CUDA device is available.")
    return "cuda:0" if preference == "cuda" else preference


class YoloDetector:
    """Frames must be `bgr24` (Ultralytics' NumPy convention)."""

    def __init__(
        self,
        weights: Path,
        *,
        device: str = "auto",
        confidence: float = 0.1,
        image_size: int = 640,
    ):
        try:
            import numpy
            from ultralytics import YOLO, settings
        except ImportError as error:  # pragma: no cover - depends on the optional extra
            raise PerceptionError(
                "Install the `perception` extra to use the YOLO detector."
            ) from error
        # Apply before model construction/prediction, also with an existing cache volume.
        settings.update({"sync": False})
        if not Path(weights).is_file():
            raise PerceptionError("The configured YOLO weights file is missing.")
        self._numpy = numpy
        self._model = YOLO(str(weights))
        self.device = resolve_device(device)
        self.confidence = confidence
        self.image_size = image_size

    def detect(self, frames: Sequence[CVFrame]) -> list[list[RawDetection]]:
        if not frames:
            return []
        if any(frame.pixel_format != "bgr24" for frame in frames):
            raise PerceptionError("The YOLO detector needs bgr24 frames.")
        images = [
            # CVFrame holds immutable bytes; Torch needs a writable NumPy view.
            self._numpy.frombuffer(frame.image, dtype=self._numpy.uint8)
            .reshape(frame.height, frame.width, 3)
            .copy()
            for frame in frames
        ]
        results = self._model.predict(
            images,
            conf=self.confidence,
            imgsz=self.image_size,
            device=self.device,
            classes=sorted(COCO_CLASSES),
            verbose=False,
        )
        return [_convert(result) for result in results]


def _convert(result: Any) -> list[RawDetection]:
    boxes = result.boxes
    detections = []
    for (x1, y1, x2, y2), index, score in zip(
        boxes.xyxyn.tolist(), boxes.cls.tolist(), boxes.conf.tolist(), strict=True
    ):
        object_class = COCO_CLASSES.get(int(index))
        if object_class is not None:
            detections.append(RawDetection(object_class, float(score), (x1, y1, x2, y2)))
    return detections
