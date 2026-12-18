"""P10 checks with a deterministic fake encoder; the real SigLIP check is opt-in.

Set RECALLCAM_SIGLIP_TEST=1 with the `embeddings` extra installed to run the real model.
"""

import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.preparation import Chunk, FrameReference
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.embeddings.siglip import resolve_device
from recallcam_shared.embeddings.vectors import (
    EmbeddingError,
    check_encoder,
    collection_name,
    normalize,
    pool,
)
from recallcam_worker.pipeline import STAGES
from recallcam_worker.stages.visual_embeddings import VisualEmbeddingStage, load_manifest
from recallcam_worker.visual_embedding import (
    PRODUCER,
    VisualFrame,
    VisualInputError,
    VisualInputs,
    embed_chunks,
    embedding_id,
)

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
OTHER = UUID("44444444-4444-4444-8444-444444444444")
START = datetime(2026, 12, 17, 10, 0, tzinfo=timezone(timedelta(hours=1)))
SCOPE = {"producer_version": "fixture/1.0", "camera_id": CAMERA, "index_revision_id": REVISION}


def config(**changes) -> ProcessingConfig:
    data = json.loads((FIXTURES / "config.json").read_text())
    return ProcessingConfig.model_validate(data | changes)


def model() -> ModelSettings:
    return config().visual_embedding_model


class FakeEncoder:
    """Reads each 'image' file as comma-separated numbers; records every call."""

    def __init__(self, settings: ModelSettings | None = None, *, drop: bool = False):
        settings = settings or model()
        self.model = settings.model_id
        self.model_version = settings.model_version
        self.embedding_space = settings.embedding_space
        self.dimensions = settings.dimensions
        self.calls: list[list[str]] = []
        self.drop = drop

    def encode_images(self, images):
        self.calls.append([path.name for path in images])
        vectors = [[float(v) for v in path.read_text().split(",")] for path in images]
        return vectors[:-1] if self.drop else vectors


def frame(tmp_path: Path, t: float, values: str, *, video=VIDEO) -> VisualFrame:
    identifier = UUID(int=round(t * 1000) + 1)
    image = tmp_path / f"{identifier}.txt"
    image.write_text(values)
    reference = FrameReference(
        **SCOPE,
        video_id=video,
        frame_id=identifier,
        t=t,
        t_abs=START + timedelta(seconds=t),
        width=320,
        height=240,
    )
    return VisualFrame(reference, image)


def chunk(index: int, t_start: float, t_end: float, status="final") -> Chunk:
    return Chunk(
        **SCOPE,
        video_id=VIDEO,
        chunk_id=f"{VIDEO}-{index:06d}",
        chunk_index=index,
        boundary_status=status,
        t_start=t_start,
        t_end=t_end,
        t_start_abs=START + timedelta(seconds=t_start),
        t_end_abs=START + timedelta(seconds=t_end),
    )


def inputs(item: Chunk, frames: list[VisualFrame], selected=None) -> VisualInputs:
    selected = selected or [f.reference.frame_id for f in frames]
    selection = FrameSelection(
        **SCOPE,
        video_id=item.video_id,
        chunk_id=item.chunk_id,
        activity_status="static",
        visual_frame_ids=selected,
        caption_skip_reason="unchanged_scene",
    )
    return VisualInputs(item, selection, frames)


def overlapping(tmp_path) -> list[VisualInputs]:
    """Chunks [0, 10] and [8, 18] share the frame at 8 s."""
    a = frame(tmp_path, 2, "1,0,0")
    shared = frame(tmp_path, 8, "0,1,0")
    b = frame(tmp_path, 14, "0,0,2")
    return [inputs(chunk(0, 0, 10), [shared, a]), inputs(chunk(1, 8, 18), [shared, b])]


# --- vector helpers ------------------------------------------------------------------


def test_normalize_rejects_wrong_size_zero_and_non_finite_vectors():
    assert normalize([3, 4], 2) == [0.6, 0.8]
    for vector, message in (([1, 2, 3], "Expected 2"), ([0, 0], "zero"), ([1, math.nan], "non")):
        with pytest.raises(EmbeddingError, match=message):
            normalize(vector, 2)


def test_mean_and_max_pooling_return_unit_vectors():
    vectors = [[1, 0], [0, 1]]
    half = 1 / math.sqrt(2)
    assert pool(vectors, "mean", 2) == pytest.approx([half, half])
    assert pool([[1, 0], [0.6, 0.8]], "max", 2) == pytest.approx(normalize([1, 0.8], 2))
    with pytest.raises(EmbeddingError, match="Unknown pooling"):
        pool(vectors, "median", 2)
    with pytest.raises(EmbeddingError, match="at least one"):
        pool([], "mean", 2)


def test_collection_names_separate_embedding_spaces():
    assert collection_name("visual", "fixture-visual-space-v1") == "visual_fixture_visual_space_v1"
    assert collection_name("visual", "siglip@1") != collection_name("visual", "siglip@2")


@pytest.mark.parametrize(
    "change",
    [{"model_version": "other"}, {"embedding_space": "other"}, {"dimensions": 4}],
)
def test_encoder_must_match_the_configured_model(change):
    encoder = FakeEncoder(model().model_copy(update=change))
    with pytest.raises(EmbeddingError, match="does not match"):
        check_encoder(model(), encoder)


# --- chunk embeddings ----------------------------------------------------------------


def test_overlapping_chunks_share_one_encoding_of_their_common_frame(tmp_path):
    encoder = FakeEncoder()
    results = embed_chunks(overlapping(tmp_path), encoder, model(), batch_size=2)

    encoded = [name for call in encoder.calls for name in call]
    assert len(encoded) == len(set(encoded)) == 3
    assert [len(call) for call in encoder.calls] == [2, 1]
    first, second = results
    assert [f.t for f in first.frames] == [2, 8]
    assert [f.t for f in second.frames] == [8, 14]
    assert second.frames[1].vector == [0, 0, 1]  # normalized
    half = 1 / math.sqrt(2)
    assert first.vector == pytest.approx([half, half, 0])
    assert first.frames[1].t_abs == START + timedelta(seconds=8)


def test_references_carry_model_space_collection_and_chunk_time(tmp_path):
    result = embed_chunks(overlapping(tmp_path), FakeEncoder(), model())[1]
    reference = result.reference
    assert reference.embedding_type == "visual"
    assert reference.chunk_id == f"{VIDEO}-000001"
    assert (reference.t_start, reference.t_end) == (8, 18)
    assert reference.t_start_abs == START + timedelta(seconds=8)
    assert reference.point_id == reference.embedding_id
    assert reference.collection == "visual_fixture_visual_space_v1"
    assert (reference.model, reference.model_version) == ("synthetic-visual-encoder", "fixture/1.0")
    assert (reference.dimensions, reference.pooling) == (3, "mean")
    assert reference.producer_version == PRODUCER


def test_embedding_ids_are_stable_and_change_with_model_or_pooling(tmp_path):
    item = chunk(0, 0, 10)
    assert embedding_id(item, model(), "mean") == embedding_id(item, model(), "mean")
    assert embedding_id(item, model(), "mean") != embedding_id(item, model(), "max")
    newer = model().model_copy(update={"model_version": "fixture/2.0"})
    assert embedding_id(item, model(), "mean") != embedding_id(item, newer, "mean")
    first = embed_chunks(overlapping(tmp_path), FakeEncoder(), model())
    again = embed_chunks(overlapping(tmp_path), FakeEncoder(), model())
    assert [r.reference for r in first] == [r.reference for r in again]


def test_invalid_inputs_are_rejected(tmp_path):
    a, b = frame(tmp_path, 2, "1,0,0"), frame(tmp_path, 4, "0,1,0")
    outside = frame(tmp_path, 12, "0,0,1")
    foreign = frame(tmp_path, 6, "0,0,1", video=OTHER)
    cases = [
        (inputs(chunk(0, 0, 10, "provisional"), [a]), "final"),
        (inputs(chunk(0, 0, 10), [a], [a.reference.frame_id, b.reference.frame_id]), "exactly"),
        (inputs(chunk(0, 0, 10), [a, b], [a.reference.frame_id]), "exactly"),
        (inputs(chunk(0, 0, 10), [a, a], [a.reference.frame_id]), "exactly"),
        (inputs(chunk(0, 0, 10), [outside]), "outside"),
        (inputs(chunk(0, 0, 10), [foreign]), "another recording"),
    ]
    for item, message in cases:
        with pytest.raises(VisualInputError, match=message):
            embed_chunks([item], FakeEncoder(), model())
    mismatched = inputs(chunk(0, 0, 10), [a])
    mismatched = VisualInputs(chunk(1, 0, 10), mismatched.selection, [a])
    with pytest.raises(VisualInputError, match="matching"):
        embed_chunks([mismatched], FakeEncoder(), model())


def test_a_frame_must_not_differ_between_chunks(tmp_path):
    a = frame(tmp_path, 8, "1,0,0")
    moved = VisualFrame(a.reference.model_copy(update={"width": 640}), a.image)
    items = [inputs(chunk(0, 0, 10), [a]), inputs(chunk(1, 8, 18), [moved])]
    with pytest.raises(VisualInputError, match="differs"):
        embed_chunks(items, FakeEncoder(), model())


def test_bad_encoder_output_fails_explicitly(tmp_path):
    with pytest.raises(EmbeddingError, match="returned 1 vectors for 2"):
        embed_chunks(overlapping(tmp_path), FakeEncoder(drop=True), model(), batch_size=2)
    item = inputs(chunk(0, 0, 10), [frame(tmp_path, 2, "1,0")])
    with pytest.raises(EmbeddingError, match="Expected 3"):
        embed_chunks([item], FakeEncoder(), model())
    with pytest.raises(VisualInputError, match="Batch size"):
        embed_chunks(overlapping(tmp_path), FakeEncoder(), model(), batch_size=0)


# --- stage -----------------------------------------------------------------------------


class FakeStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload(self, path, bucket, key, content_type):
        assert content_type == "application/json"
        self.objects[key] = path.read_bytes()


class FakeWriter:
    def __init__(self, settings: ProcessingConfig, checkpoint: Checkpoint | None = None):
        self.checkpoint = checkpoint
        self._settings = settings
        self.saved: list[tuple] = []

    @property
    def settings(self):
        return self._settings

    @property
    def camera(self):
        raise AssertionError("P10 does not read the camera configuration")

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        assert persist is None
        self.saved.append((batch_index, manifest.key, processed, total, unit))


def job_context(video=VIDEO) -> JobContext:
    return JobContext(
        producer_version="fixture/1.0",
        video_id=video,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        job_id=UUID("55555555-5555-4555-8555-555555555555"),
        source=StorageReference(bucket="recallcam", key=f"videos/{video}/a/original.mp4"),
        config_revision="fixture-pipeline-v1",
        camera_config_revision=UUID("66666666-6666-4666-8666-666666666666"),
    )


def three_chunks(tmp_path) -> list[VisualInputs]:
    return overlapping(tmp_path) + [
        inputs(chunk(2, 16, 26), [frame(tmp_path, 20, "1,1,1")]),
    ]


def test_stage_writes_batch_manifests_then_resumes_after_a_checkpoint(tmp_path):
    storage = FakeStorage()
    items = three_chunks(tmp_path)
    stage = VisualEmbeddingStage(lambda c: list(reversed(items)), FakeEncoder(), storage, 2)
    writer = FakeWriter(config(batch_size=4))
    stage(job_context(), writer)

    prefix = f"videos/{VIDEO}/indexes/{REVISION}/visual_embeddings"
    assert writer.saved == [
        (0, f"{prefix}/000000.json", 2, 3, "chunks"),
        (1, f"{prefix}/000001.json", 3, 3, "chunks"),
    ]
    loaded = []
    for _, key, *_ in writer.saved:
        path = tmp_path / Path(key).name
        path.write_bytes(storage.objects[key])
        loaded += load_manifest(path)
    expected = embed_chunks(items, FakeEncoder(), model())
    assert [r.reference for r in loaded] == [r.reference for r in expected]
    for got, want in zip(loaded, expected, strict=True):
        assert got.vector == pytest.approx(want.vector)
    assert loaded[0].frames == expected[0].frames

    checkpoint = Checkpoint(
        producer_version="p03/1.0",
        job_id=job_context().job_id,
        index_revision_id=REVISION,
        config_revision="fixture-pipeline-v1",
        stage=StageName.VISUAL_EMBEDDINGS,
        batch_index=0,
        output_manifest=StorageReference(bucket="recallcam", key=writer.saved[0][1]),
        claim_token=UUID("77777777-7777-4777-8777-777777777777"),
    )
    before = dict(storage.objects)
    encoder = FakeEncoder()
    resumed = FakeWriter(config(batch_size=4), checkpoint)
    VisualEmbeddingStage(lambda c: items, encoder, storage, 2)(job_context(), resumed)
    assert resumed.saved == [writer.saved[1]]
    assert len(encoder.calls) == 1  # only the last chunk's frame
    assert storage.objects == before


def test_stage_rejects_foreign_or_duplicate_chunks_and_bad_batches(tmp_path):
    items = three_chunks(tmp_path)
    cases = [
        (VisualEmbeddingStage(lambda c: items, FakeEncoder(), FakeStorage()), OTHER, "another"),
        (
            VisualEmbeddingStage(lambda c: items + items[:1], FakeEncoder(), FakeStorage()),
            VIDEO,
            "once",
        ),
        (VisualEmbeddingStage(lambda c: [], FakeEncoder(), FakeStorage()), VIDEO, "No chunks"),
        (VisualEmbeddingStage(lambda c: items, FakeEncoder(), FakeStorage(), 0), VIDEO, "at least"),
    ]
    for stage, video, message in cases:
        with pytest.raises(VisualInputError, match=message):
            stage(job_context(video), FakeWriter(config()))


def test_stage_refuses_an_encoder_other_than_the_configured_one(tmp_path):
    encoder = FakeEncoder(model().model_copy(update={"model_version": "fixture/2.0"}))
    stage = VisualEmbeddingStage(lambda c: three_chunks(tmp_path), encoder, FakeStorage())
    with pytest.raises(EmbeddingError, match="does not match"):
        stage(job_context(), FakeWriter(config()))


def test_stage_is_not_registered_until_the_pipeline_is_complete():
    stage = next(s for s in STAGES if s.name == StageName.VISUAL_EMBEDDINGS)
    assert stage.run is None


# --- SigLIP adapter ----------------------------------------------------------------------


def fake_torch(cuda=False, mps=False):
    return SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: cuda),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: mps)),
    )


def test_device_selection_prefers_cuda_then_mps_and_checks_explicit_choices():
    assert resolve_device("auto", fake_torch(cuda=True, mps=True)) == "cuda"
    assert resolve_device("auto", fake_torch(mps=True)) == "mps"
    assert resolve_device("auto", fake_torch()) == "cpu"
    assert resolve_device("cpu", fake_torch(cuda=True)) == "cpu"
    with pytest.raises(EmbeddingError, match="CUDA is unavailable"):
        resolve_device("cuda", fake_torch())
    with pytest.raises(EmbeddingError, match="MPS is unavailable"):
        resolve_device("mps", fake_torch())
    with pytest.raises(EmbeddingError, match="Unknown"):
        resolve_device("tpu", fake_torch())


def siglip_settings() -> ModelSettings:
    return ModelSettings(
        model_id=os.environ.get(
            "RECALLCAM_SIGLIP_MODEL", "google/siglip-base-patch16-256-multilingual"
        ),
        model_version=os.environ.get("RECALLCAM_SIGLIP_REVISION", "main"),
        embedding_space="siglip-base-256-multilingual",
        dimensions=768,
    )


@pytest.mark.skipif(
    os.environ.get("RECALLCAM_SIGLIP_TEST") != "1", reason="set RECALLCAM_SIGLIP_TEST=1"
)
def test_real_siglip_matches_colours_in_english_and_french(tmp_path):
    from PIL import Image

    from recallcam_shared.embeddings.siglip import SigLIPEncoder

    encoder = SigLIPEncoder(siglip_settings(), device="cpu")
    paths = []
    for name, colour in (("red", (220, 20, 20)), ("blue", (20, 20, 220))):
        path = tmp_path / f"{name}.png"
        Image.new("RGB", (256, 256), colour).save(path)
        paths.append(path)
    images = encoder.encode_images(paths)
    texts = encoder.encode(["a red image", "a blue image", "une image rouge", "une image bleue"])
    assert all(len(v) == 768 for v in images + texts)
    assert all(math.isclose(math.fsum(x * x for x in v), 1, rel_tol=1e-5) for v in images + texts)

    def score(image, text):
        return math.fsum(a * b for a, b in zip(image, text, strict=True))

    red, blue = images
    for red_text, blue_text in ((texts[0], texts[1]), (texts[2], texts[3])):
        assert score(red, red_text) > score(red, blue_text)
        assert score(blue, blue_text) > score(blue, red_text)
