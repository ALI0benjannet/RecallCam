"""Resolve the P08 detector weights a job's profile names, pinned by content hash.

`cv_model.model_id` is a bare file name inside `CV_WEIGHTS_DIR`; `cv_model.model_version` is
`sha256:<64 hex>` of that file. The hash, not the file name, identifies the model, so a
replaced or corrupted file fails the job instead of silently changing detections that are
already keyed by `model_id@model_version`. Nothing is downloaded at run time.
"""

import hashlib
import re
from pathlib import Path

from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_worker.perception import PerceptionError

PINNED = re.compile(r"sha256:([0-9a-f]{64})")
SUFFIXES = (".pt", ".onnx", ".engine", ".torchscript")


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_cv_weights(folder: Path, model: ModelSettings) -> Path:
    name = model.model_id
    if Path(name).name != name or name in {".", ".."} or "\\" in name or "/" in name:
        raise PerceptionError("cv_model.model_id must be a weights file name, not a path.")
    if not name.endswith(SUFFIXES):
        raise PerceptionError(
            "cv_model.model_id must name a detector weights file (" + ", ".join(SUFFIXES) + ")."
        )
    pinned = PINNED.fullmatch(model.model_version)
    if pinned is None:
        raise PerceptionError("cv_model.model_version must pin the weights as sha256:<64 hex>.")
    path = folder / name
    if not path.is_file():
        raise PerceptionError(f"CV weights {name} are missing from CV_WEIGHTS_DIR.")
    if file_digest(path) != pinned.group(1):
        raise PerceptionError(f"CV weights {name} do not match cv_model.model_version.")
    return path
