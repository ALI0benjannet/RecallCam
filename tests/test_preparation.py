"""P06 checks: pure timeline planning, plus FFmpeg extraction on generated test clips.

The clips are synthetic FFmpeg test patterns. They exercise decoding and timestamps,
not real footage, camera-days or downstream indexing.
"""

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.media import MediaInfo, probe_video
from recallcam_shared.settings import Settings
from recallcam_worker.pipeline import STAGES
from recallcam_worker.preparation import (
    PRODUCER,
    PlannedFrame,
    PreparationError,
    Recording,
    describe_source,
    extract_frames,
    frame_reference,
    plan_preparation,
)
from recallcam_worker.stages.prepare import PrepareStage, StoredRecording, load_manifest

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
START = datetime(2026, 12, 17, 10, 0, tzinfo=timezone(timedelta(hours=1)))
SOURCE_REF = StorageReference(
    bucket="recallcam", key=f"videos/{VIDEO}/attempt/original.mp4", content_type="video/mp4"
)
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg/FFprobe not installed")


def source(duration=20.0, fps=25.0, revision=REVISION) -> VideoSource:
    return VideoSource(
        producer_version=PRODUCER,
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=revision,
        recording_start=START,
        duration_seconds=duration,
        width=160,
        height=90,
        frame_rate=fps,
        source=SOURCE_REF,
    )


def plan(src=None, *, start=0.0, chunk=10.0, overlap=2.0, interval=2.0, batch=64):
    return plan_preparation(
        src or source(),
        video_start=start,
        chunk_seconds=chunk,
        overlap_seconds=overlap,
        keyframe_interval=interval,
        frames_per_batch=batch,
    )


def targets(result, chunk):
    by_id = {f.frame_id: f.target for f in result.frames}
    return [by_id[i] for i in chunk.candidate_frame_ids]


# --- Planning (no FFmpeg) -----------------------------------------------------------


def test_overlapping_provisional_chunks_and_shared_candidate_frames():
    result = plan()
    assert [(c.t_start, c.t_end) for c in result.chunks] == [(0, 10), (8, 18), (16, 20)]
    assert [f.target for f in result.frames] == [0, 2, 4, 6, 8, 10, 12, 14, 16, 18]
    assert [targets(result, c) for c in result.chunks] == [
        [0, 2, 4, 6, 8],
        [8, 10, 12, 14, 16],
        [16, 18],
    ]
    # Overlap regions reference the same frame, so its work is done once.
    assert result.chunks[0].candidate_frame_ids[-1] == result.chunks[1].candidate_frame_ids[0]
    for index, chunk in enumerate(result.chunks):
        assert chunk.chunk_id == f"{VIDEO}-{index:06d}"
        assert chunk.boundary_status == "provisional"
        assert chunk.t_start_abs == START + timedelta(seconds=chunk.t_start)
        assert Chunk.model_validate_json(chunk.model_dump_json()) == chunk


def test_exact_multiple_duration_stops_without_an_empty_tail():
    result = plan(source(duration=18))
    assert [(c.t_start, c.t_end) for c in result.chunks] == [(0, 10), (8, 18)]
    # 18 s has no decodable frame in [18, 18.04): the last target is 16.
    assert result.frames[-1].target == 16


def test_short_final_chunk_is_truncated_to_the_recording():
    result = plan(source(duration=12.5))
    assert result.chunks[-1].t_end == 12.5
    assert result.chunks[-1].t_end_abs == START + timedelta(seconds=12.5)


def test_identifiers_are_deterministic_and_revision_scoped():
    first, again = plan(), plan()
    assert [f.frame_id for f in first.frames] == [f.frame_id for f in again.frames]
    other = plan(source(revision=UUID("33333333-3333-4333-8333-333333333334")))
    assert not {f.frame_id for f in first.frames} & {f.frame_id for f in other.frames}


def test_late_stream_start_skips_targets_before_the_first_frame():
    result = plan(start=0.5)
    assert result.frames[0].target == 2
    assert targets(result, result.chunks[0]) == [2, 4, 6, 8]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"chunk": 10, "overlap": 3}, "multiples of the keyframe interval"),
        ({"chunk": 10, "overlap": 10}, "smaller than the chunk duration"),
        ({"interval": 0.02}, "shorter than one source frame"),
        ({"batch": 0}, "at least one frame"),
        ({"start": 25}, "outside the recording duration"),
    ],
)
def test_invalid_settings_are_rejected(options, message):
    with pytest.raises(PreparationError, match=message):
        plan(**options)


def test_too_short_recording_is_rejected():
    with pytest.raises(PreparationError, match="too short"):
        plan(source(duration=0.6), start=0.5)


def test_batches_bound_frames_and_emit_each_chunk_once():
    result = plan(batch=3)
    assert [len(b.frames) for b in result.batches] == [3, 3, 3, 1]
    assert [b.frames_done for b in result.batches] == [3, 6, 9, 10]
    emitted = [c.chunk_id for b in result.batches for c in b.chunks]
    assert emitted == [c.chunk_id for c in result.chunks]
    for batch in result.batches:
        decoded = {f.frame_id for done in result.batches[: batch.index + 1] for f in done.frames}
        for chunk in batch.chunks:
            # A chunk is emitted only once all its candidate frames exist.
            assert set(chunk.candidate_frame_ids) <= decoded


def test_source_without_frame_rate_is_rejected():
    recording = Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF)
    with pytest.raises(PreparationError, match="frame rate"):
        describe_source(recording, MediaInfo(20, 160, 90, None, "h264"))


def test_stage_is_not_registered_until_the_pipeline_is_complete():
    assert next(s for s in STAGES if s.name == StageName.PREPARE).run is None


# --- FFmpeg extraction on generated clips -------------------------------------------


def make_clip(path: Path, *, rate="25", seconds=12, codec="libx264") -> Path:
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi",
            "-i", f"testsrc2=size=160x90:rate={rate}", "-t", str(seconds),
            "-c:v", codec, "-g", "50", "-pix_fmt", "yuv420p", "-y", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


def reference_frame(clip: Path, index: int, destination: Path) -> bytes:
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(clip), "-vf", f"select=eq(n\\,{index})",
            "-frames:v", "1", "-fps_mode", "passthrough", "-y", str(destination),
        ],
        check=True,
    )  # fmt: skip
    return destination.read_bytes()


def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")


@needs_ffmpeg
def test_extracted_frames_match_full_decode_pixel_for_pixel(tmp_path):
    clip = make_clip(tmp_path / "clip.mp4")
    info = probe_video(clip, settings(tmp_path))
    src = describe_source(Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF), info)
    result = plan(src, batch=4)
    batch = result.batches[1]  # starts mid-file, past a keyframe boundary
    decoded = extract_frames(
        clip,
        batch.frames,
        src.frame_rate,
        tmp_path / "out",
        settings(tmp_path),
        timeout_seconds=60,
        image_format="png",
    )
    assert [d.t for d in decoded] == [f.target for f in batch.frames]
    for item in decoded:
        index = round(item.t * 25)
        expected = reference_frame(clip, index, tmp_path / f"ref-{index}.png")
        assert item.path.read_bytes() == expected
        reference = frame_reference(src, item)
        assert reference.source_frame_index == index
        assert reference.t_abs == START + timedelta(seconds=item.t)
        assert FrameReference.model_validate_json(reference.model_dump_json()) == reference


@needs_ffmpeg
def test_non_integer_rate_takes_the_first_frame_at_or_after_each_target(tmp_path):
    clip = make_clip(tmp_path / "ntsc.avi", rate="30000/1001", seconds=7, codec="mpeg4")
    info = probe_video(clip, settings(tmp_path))
    src = describe_source(Recording(VIDEO, CAMERA, REVISION, START, SOURCE_REF), info)
    result = plan(src)
    decoded = extract_frames(
        clip, result.frames, src.frame_rate, tmp_path / "out", settings(tmp_path),
        timeout_seconds=60,
    )  # fmt: skip
    period = 1001 / 30000
    assert len(decoded) == len(result.frames)
    for item in decoded:
        assert item.planned.target - 1e-3 <= item.t < item.planned.target + period


@needs_ffmpeg
def test_missing_frames_fail_explicitly(tmp_path):
    clip = make_clip(tmp_path / "clip.mp4", seconds=6)
    beyond = [PlannedFrame(i, t, UUID(int=i + 1)) for i, t in enumerate([4.0, 8.0, 10.0])]
    with pytest.raises(PreparationError, match="Decoded 1 of 3"):
        extract_frames(clip, beyond, 25, tmp_path / "out", settings(tmp_path), timeout_seconds=60)


@needs_ffmpeg
def test_undecodable_original_fails_safely(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00" * 4096)
    frame = [PlannedFrame(0, 0.0, UUID(int=1))]
    with pytest.raises(PreparationError, match="could not decode") as error:
        extract_frames(broken, frame, 25, tmp_path / "out", settings(tmp_path), timeout_seconds=60)
    assert str(tmp_path) not in str(error.value)


# --- Stage over the P03 writer interface --------------------------------------------


class FakeStorage:
    def __init__(self, original: Path):
        self.original = original
        self.objects: dict[str, bytes] = {}

    def download(self, bucket, key, destination, max_bytes):
        assert key == SOURCE_REF.key and self.original.stat().st_size <= max_bytes
        shutil.copyfile(self.original, destination)

    def upload(self, path, bucket, key, content_type):
        self.objects[key] = path.read_bytes()


class FakeWriter:
    def __init__(self, config: ProcessingConfig, checkpoint: Checkpoint | None = None):
        self.checkpoint = checkpoint
        self._config = config
        self.saved: list[tuple] = []

    @property
    def settings(self):
        return self._config

    @property
    def camera(self):
        raise AssertionError("P06 does not read the camera configuration")

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        assert persist is None
        self.saved.append((batch_index, manifest.key, processed, total, unit))


def job_context() -> JobContext:
    return JobContext(
        producer_version="fixture/1.0",
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        job_id=UUID("55555555-5555-4555-8555-555555555555"),
        source=SOURCE_REF,
        config_revision="fixture-pipeline-v1",
        camera_config_revision=UUID("66666666-6666-4666-8666-666666666666"),
    )


def config() -> ProcessingConfig:
    data = json.loads((FIXTURES / "config.json").read_text())
    return ProcessingConfig.model_validate(data | {"chunk_overlap_seconds": 2})


@needs_ffmpeg
def test_stage_checkpoints_frames_and_manifests_then_resumes(tmp_path):
    clip = make_clip(tmp_path / "clip.mp4", seconds=12)
    storage = FakeStorage(clip)
    stage = PrepareStage(
        storage,
        lambda context: StoredRecording(START, clip.stat().st_size),
        settings(tmp_path),
        frames_per_batch=4,
    )
    writer = FakeWriter(config())
    stage(job_context(), writer)

    prefix = f"videos/{VIDEO}/indexes/{REVISION}"
    assert writer.saved == [
        (0, f"{prefix}/prepare/000000.json", 4, 6, "frames"),
        (1, f"{prefix}/prepare/000001.json", 6, 6, "frames"),
    ]
    manifests = []
    for _, key, *_ in writer.saved:
        path = tmp_path / Path(key).name
        path.write_bytes(storage.objects[key])
        manifests.append(load_manifest(path))
    frames = [f for m in manifests for f in m["frames"]]
    chunks = [c for m in manifests for c in m["chunks"]]
    assert [f.t for f in frames] == [0, 2, 4, 6, 8, 10]
    assert [(c.t_start, c.t_end) for c in chunks] == [(0, 10), (8, 12)]
    for frame in frames:
        image = storage.objects[frame.storage.key]
        assert image[:2] == b"\xff\xd8"  # JPEG
    # Resume after batch 0: only the remaining batch is decoded and saved again.
    checkpoint = Checkpoint(
        producer_version="p03/1.0",
        job_id=job_context().job_id,
        index_revision_id=REVISION,
        config_revision="fixture-pipeline-v1",
        stage=StageName.PREPARE,
        batch_index=0,
        output_manifest=StorageReference(bucket="recallcam", key=writer.saved[0][1]),
        claim_token=UUID("77777777-7777-4777-8777-777777777777"),
    )
    resumed = FakeWriter(config(), checkpoint)
    before = dict(storage.objects)
    stage(job_context(), resumed)
    assert resumed.saved == [writer.saved[1]]
    # Stable identifiers: the replayed batch rewrites the same keys, nothing new appears.
    assert storage.objects.keys() == before.keys()
    assert storage.objects[writer.saved[1][1]] == before[writer.saved[1][1]]
