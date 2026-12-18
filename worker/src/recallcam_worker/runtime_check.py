"""Offline worker packaging check. Random tiny model, no pretrained weights or quality claim."""

import os
import tempfile
from importlib.metadata import requires, version
from pathlib import Path

from recallcam_shared.embeddings.siglip import _runtime, resolve_device
from recallcam_shared.embeddings.vectors import normalize


def main() -> None:
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    environment = default_environment() | {"extra": "embeddings"}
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


if __name__ == "__main__":
    main()
