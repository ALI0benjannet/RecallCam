"""P08 stage end to end: real FFmpeg decoding through the P06 CV stream, then resume."""

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.enums import Colour, EventType, ObjectClass
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.contracts.perception import CameraConfiguration
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.settings import Settings
from recallcam_worker.perception import RawDetection
from recallcam_worker.pipeline import STAGES
from recallcam_worker.stages.perception import PerceptionStage, load_manifest
from recallcam_worker.stages.prepare import StoredRecording

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
SOURCE = StorageReference(bucket="recallcam", key=f"videos/{VIDEO}/a/original.mp4")
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg/FFprobe not installed")


def make_clip(path: Path) -> Path:
    """Eight seconds at 25 FPS: a red figure walks right over a grey background."""
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x5a5a5a:size=320x240:rate=25",
            "-f", "lavfi", "-i", "color=c=0xC81419:size=40x120:rate=25",
            "-filter_complex", "[0][1]overlay=x='20+t*30':y=60:eval=frame",
            "-t", "8", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25", "-y", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


class RedFigureDetector:
    """Finds the red pixels' bounding box; a stand-in for YOLO that needs no weights."""

    def __init__(self):
        self.frames = 0

    def detect(self, frames):
        results = []
        for frame in frames:
            assert frame.pixel_format == "bgr24"
            self.frames += 1
            xs, ys = [], []
            data, width = frame.image, frame.width
            for y in range(0, frame.height, 2):
                for x in range(0, width, 2):
                    b, g, r = data[(y * width + x) * 3 : (y * width + x) * 3 + 3]
                    if r > 150 and g < 80 and b < 80:
                        xs.append(x)
                        ys.append(y)
            if xs:
                box = (
                    min(xs) / width,
                    min(ys) / frame.height,
                    (max(xs) + 2) / width,
                    (max(ys) + 2) / frame.height,
                )
                results.append([RawDetection(ObjectClass.PERSON, 0.9, box)])
            else:
                results.append([])
        return results


class FakeStorage:
    def __init__(self, original: Path):
        self.original = original
        self.objects: dict[str, bytes] = {}

    def download(self, bucket, key, destination, max_bytes):
        if key == SOURCE.key:
            shutil.copyfile(self.original, destination)
        else:
            Path(destination).write_bytes(self.objects[key])

    def upload(self, path, bucket, key, content_type):
        assert content_type == "application/json"
        self.objects[key] = Path(path).read_bytes()


class Interrupted(Exception):
    pass


DOORWAY = UUID("99999999-9999-4999-8999-999999999992")
# A vertical line through the middle, drawn top to bottom: its positive side is the left
# half, so walking left to right goes positive → negative, which this line counts as entry.
CAMERA_CONFIGURATION = CameraConfiguration(
    producer_version="test",
    camera_id=CAMERA,
    configuration_id=UUID("99999999-9999-4999-8999-999999999991"),
    version=1,
    reference_frame_id=UUID(int=1),
    lines=[
        {
            "line_id": DOORWAY,
            "name": "Doorway",
            "start": {"x": 0.5, "y": 0.1},
            "end": {"x": 0.5, "y": 0.95},
            "entry_direction": "positive_to_negative",
        }
    ],
)


class FakeSession:
    def __init__(self):
        self.rows = {}

    def merge(self, row):
        key = getattr(row, "event_id", None) or (row.index_revision_id, row.video_id, row.track_id)
        self.rows[(type(row).__name__, key)] = row


class FakeWriter:
    def __init__(self, config, checkpoint=None, stop_after=None, session=None):
        self.checkpoint = checkpoint
        self._config = config
        self.stop_after = stop_after
        self.saved = []
        self.session = session if session is not None else FakeSession()

    @property
    def settings(self):
        return self._config

    @property
    def camera(self):
        return CAMERA_CONFIGURATION

    def save(self, batch_index, manifest, *, processed, total, unit, persist=None):
        assert persist is not None
        persist(self.session)  # same transaction as the checkpoint in DurableCheckpoints
        self.saved.append((batch_index, manifest.key, processed, total, unit))
        if self.stop_after is not None and batch_index == self.stop_after:
            raise Interrupted


def context() -> JobContext:
    return JobContext(
        producer_version="fixture/1.0",
        video_id=VIDEO,
        camera_id=CAMERA,
        index_revision_id=REVISION,
        job_id=UUID("55555555-5555-4555-8555-555555555555"),
        source=SOURCE,
        config_revision="fixture-pipeline-v1",
        camera_config_revision=UUID("66666666-6666-4666-8666-666666666666"),
    )


def config() -> ProcessingConfig:
    return ProcessingConfig.model_validate(json.loads((FIXTURES / "config.json").read_text()))


def stage(tmp_path, clip, storage):
    return PerceptionStage(
        storage,
        lambda _: StoredRecording(START, clip.stat().st_size),
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        RedFigureDetector(),
        frames_per_batch=12,
    )


def manifests(storage, writer, tmp_path):
    loaded = []
    for _, key, *_ in writer.saved:
        path = tmp_path / Path(key).name
        path.write_bytes(storage.objects[key])
        loaded.append(load_manifest(path))
    return loaded


def test_stage_is_not_registered_until_the_pipeline_is_complete():
    assert next(s for s in STAGES if s.name == StageName.PERCEPTION).run is None


@needs_ffmpeg
def test_stage_tracks_a_figure_through_real_decoding_and_resumes_identically(tmp_path):
    clip = make_clip(tmp_path / "clip.mp4")
    storage = FakeStorage(clip)
    writer = FakeWriter(config())
    stage(tmp_path, clip, storage)(context(), writer)

    prefix = f"videos/{VIDEO}/indexes/{REVISION}/perception"
    assert [s[0] for s in writer.saved] == [0, 1, 2, 3]
    assert [s[1] for s in writer.saved] == [f"{prefix}/{i:06d}.json" for i in range(4)]
    assert writer.saved[-1][2:] == (40, 40, "frames")  # 8 s at 5 FPS
    loaded = manifests(storage, writer, tmp_path)
    tracks = [t for m in loaded for t in m["tracks"]]
    observations = [o for m in loaded for o in m["observations"]]
    assert len(tracks) == 1
    track = tracks[0]
    assert track.object_class == ObjectClass.PERSON and track.t_start == 0
    assert track.t_end == pytest.approx(8.0)
    assert track.attributes.upper_colour == Colour.RED
    assert len(observations) == 40
    xs = [o.bbox.x for o in sorted(observations, key=lambda o: o.t)]
    assert xs == sorted(xs) and xs[-1] > xs[0] + 0.6  # walks right, in the original viewpoint
    events = [e for m in loaded for e in m["events"]]
    assert [(e.event_type, e.line_id, e.track_id) for e in events] == [
        (EventType.ENTRY, DOORWAY, track.track_id)
    ]
    # Ground point x = 40 + 30 t px of 320 passes 0.5 at t = 4 s; first clear frame after it.
    assert 4.0 <= events[0].t <= 4.4
    assert events[0].chunk_ids == [f"{VIDEO}-000000"]
    # P09 selection: the 8 s clip is one final chunk, active, citing the crossing.
    selected = [
        (c, sel) for m in loaded for c, sel in zip(m["chunks"], m["selections"], strict=True)
    ]
    assert len(selected) == 1
    chunk, selection = selected[0]
    assert chunk.boundary_status == "final" and (chunk.t_start, chunk.t_end) == (0, 8)
    assert selection.activity_status == "active"
    assert {"new_track", "line_crossing", "motion"} <= set(selection.activity_reasons)
    assert selection.event_ids == [events[0].event_id]
    assert 1 <= len(selection.vlm_frame_ids) <= 4
    assert set(selection.vlm_frame_ids) <= set(chunk.candidate_frame_ids)
    stored = {kind for kind, _ in writer.session.rows}
    assert stored == {"TrackRecord", "EventRecord"} and len(writer.session.rows) == 2

    # Crash after batch 1 was committed, then resume from its checkpoint.
    crashed = FakeStorage(clip)
    first = FakeWriter(config(), stop_after=1)
    with pytest.raises(Interrupted):
        stage(tmp_path, clip, crashed)(context(), first)
    checkpoint = Checkpoint(
        producer_version="p03/1.0",
        job_id=context().job_id,
        index_revision_id=REVISION,
        config_revision="fixture-pipeline-v1",
        stage=StageName.PERCEPTION,
        batch_index=1,
        output_manifest=StorageReference(bucket="recallcam", key=first.saved[1][1]),
        claim_token=UUID("77777777-7777-4777-8777-777777777777"),
    )
    resumed_stage = stage(tmp_path, clip, crashed)
    resumed = FakeWriter(config(), checkpoint, session=first.session)
    resumed_stage(context(), resumed)
    assert resumed.saved == writer.saved[2:]
    assert resumed_stage.detector.frames == 16  # only batches 2 and 3 (12 + 4 frames) ran
    assert crashed.objects == storage.objects  # byte-identical manifests
    # The database ends with the same rows as the uninterrupted run, without duplicates.
    assert {k: v.record for k, v in resumed.session.rows.items()} == {
        k: v.record for k, v in writer.session.rows.items()
    }


def test_stage_uses_source_end_without_shifting_last_seen_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_perception import OracleDetector, frame

    from recallcam_worker.selection import SelectionBuilder

    original = tmp_path / "original.bin"
    original.write_bytes(b"synthetic-decoder-input")
    storage = FakeStorage(original)
    monkeypatch.setattr(
        "recallcam_worker.stages.perception.probe_video",
        lambda *a: SimpleNamespace(
            duration=1.936,
            frame_rate=25,
            width=160,
            height=120,
            relative_video_start=0,
            video_end=1.936,
        ),
    )
    # Decoded PTS need not equal the nominal requested slots (VFR / short MPEG gaps).
    monkeypatch.setattr(
        "recallcam_worker.stages.perception.iter_cv_frames",
        lambda *a, **kw: iter(frame(k) for k in range(10)),
    )
    ended = []
    old = SelectionBuilder.track_ended

    def record_end(self, track_id, last_t):
        ended.append(last_t)
        old(self, track_id, last_t)

    monkeypatch.setattr(SelectionBuilder, "track_ended", record_end)
    writer = FakeWriter(config())
    PerceptionStage(
        storage,
        lambda _: StoredRecording(START, original.stat().st_size),
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        OracleDetector(),
    )(context(), writer)
    loaded = manifests(storage, writer, tmp_path)
    tracks = [t for m in loaded for t in m["tracks"]]
    assert tracks and all(t.t_end == 1.936 for t in tracks)
    assert ended and all(t == 1.8 for t in ended)
