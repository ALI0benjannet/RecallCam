"""Offline CV/embedding packaging checks with random weights, not quality benchmarks."""

import os
import tempfile
from importlib.metadata import requires, version
from pathlib import Path

from recallcam_shared.embeddings.siglip import _runtime, resolve_device
from recallcam_shared.embeddings.vectors import normalize


def main() -> None:
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    for extra in ("embeddings", "perception"):
        environment = default_environment() | {"extra": extra}
        for value in requires("recallcam") or []:
            requirement = Requirement(value)
            if not requirement.marker or requirement.marker.evaluate(environment):
                if version(requirement.name) not in requirement.specifier:
                    raise RuntimeError(f"Worker runtime does not satisfy {requirement}.")
    torch, image, _ = _runtime()
    import sentencepiece
    from google.protobuf import descriptor_pb2
    from transformers import AutoModel, SiglipConfig, SiglipImageProcessor

    sentencepiece.SentencePieceProcessor()
    if descriptor_pb2.DESCRIPTOR is None:
        raise RuntimeError("Protobuf runtime is unavailable.")
    # The bundled deployment is CPU-only on either supported Linux architecture.
    if torch.version.cuda is not None:
        raise RuntimeError("Expected the locked CPU worker runtime.")
    device = resolve_device(os.environ.get("EMBEDDING_DEVICE", "auto"), torch)
    cache = Path(os.environ["HF_HOME"])
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=cache) as probe:
        probe.write(b"worker-cache-check")

    torch.set_num_threads(1)
    config = SiglipConfig(
        text_config={
            "vocab_size": 128,
            "hidden_size": 32,
            "intermediate_size": 64,
            "num_hidden_layers": 1,
            "num_attention_heads": 4,
            "max_position_embeddings": 64,
        },
        vision_config={
            "hidden_size": 32,
            "intermediate_size": 64,
            "num_hidden_layers": 1,
            "num_attention_heads": 4,
            "image_size": 32,
            "patch_size": 16,
        },
    )
    model = AutoModel.from_config(config).to(device).eval()
    processor = SiglipImageProcessor(size={"height": 32, "width": 32})
    pictures = processor(images=[image.new("RGB", (48, 36), "red")], return_tensors="pt")
    with torch.inference_mode():
        visual = model.get_image_features(**pictures.to(device))
        textual = model.get_text_features(
            input_ids=torch.ones((1, 64), dtype=torch.long, device=device)
        )
    for features in (visual, textual):
        if tuple(features.shape) != (1, 32):
            raise RuntimeError("Unexpected synthetic SigLIP vector shape.")
        normalize(features[0].float().cpu().tolist(), 32)
    # Import metadata also checks tokenizer support dependencies absent from the base image.
    versions = ", ".join(
        f"{name}={version(name)}"
        for name in ("torch", "transformers", "pillow", "sentencepiece", "protobuf")
    )
    print(f"PASS Offline worker runtime ({device}; {versions}); writable model cache.")
    check_perception(torch)


def check_perception(torch) -> None:
    import json
    from datetime import UTC, datetime
    from importlib.metadata import PackageNotFoundError
    from uuid import uuid4

    import cv2
    import numpy as np
    import torchvision
    import ultralytics
    from ultralytics import YOLO, settings

    from recallcam_shared.contracts.preparation import FrameReference
    from recallcam_worker.preparation import CVFrame
    from recallcam_worker.yolo_detector import YoloDetector

    for name in ("opencv-python", "ultralytics"):
        try:
            version(name)
        except PackageNotFoundError:
            pass
        else:
            raise RuntimeError(f"Unexpected overlapping distribution: {name}.")
    if not torchvision.__version__.endswith("+cpu"):
        raise RuntimeError("Expected the CPU torchvision build.")
    selected = torchvision.ops.nms(
        torch.tensor([[0.0, 0, 10, 10], [1.0, 1, 9, 9]]),
        torch.tensor([0.9, 0.8]),
        0.5,
    )
    if selected.tolist() != [0]:
        raise RuntimeError("Torchvision native NMS is unavailable/incompatible.")
    pixels = np.zeros((64, 64, 3), dtype=np.uint8)
    encoded, image = cv2.imencode(".png", pixels)
    if not encoded or cv2.imdecode(image, cv2.IMREAD_COLOR).shape != (64, 64, 3):
        raise RuntimeError("OpenCV image encoding is unavailable.")
    cache = Path(os.environ["YOLO_CONFIG_DIR"])
    cache.mkdir(parents=True, exist_ok=True)
    settings.update({"sync": False})
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        root = Path(folder)
        cfg = root / "yolo11n.yaml"
        cfg.write_text(
            (Path(ultralytics.__file__).parent / "cfg/models/11/yolo11.yaml").read_text()
        )
        model = YOLO(str(cfg), task="detect")
        weights = root / "random.pt"
        model.save(str(weights))
        # Simulate a persisted setting from an older/manual installation.
        settings.update({"sync": True})
        detector = YoloDetector(weights, device="cpu", image_size=64)
        ref = FrameReference(
            producer_version="runtime-check/1",
            video_id=uuid4(),
            camera_id=uuid4(),
            index_revision_id=uuid4(),
            frame_id=uuid4(),
            t=0,
            t_abs=datetime(2000, 1, 1, tzinfo=UTC),
            width=64,
            height=64,
        )
        frames = [CVFrame(ref, pixels.tobytes(), 64, 64, "bgr24")]
        detections = detector.detect(frames)
        if len(detections) != 1:
            raise RuntimeError("P08 detector did not return one result per frame.")
    if settings["sync"] is not False or json.loads(Path(settings.file).read_text())["sync"]:
        raise RuntimeError("Ultralytics analytics/sync must stay disabled.")
    print(
        "PASS Offline P08 adapter (random YOLO11n; CPU torchvision NMS; OpenCV; "
        f"ultralytics-opencv-headless={version('ultralytics-opencv-headless')}; "
        f"torchvision={version('torchvision')}; opencv={version('opencv-python-headless')}); "
        "writable CV cache; sync disabled."
    )


if __name__ == "__main__":
    main()
