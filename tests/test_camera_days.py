"""P05 camera-day checks. Generated colour clips stand in for UCF-Crime footage.

No real dataset clip, UCA file or 2-8 hour build is used here.
"""

import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from recallcam_shared.camera_days.__main__ import DEFAULT_MANIFEST, main
from recallcam_shared.camera_days.build import (
    build_camera_day,
    count_frames,
    probe_sources,
    sha256_file,
)
from recallcam_shared.camera_days.models import CameraDaySpec, FootageManifest, FootageSource
from recallcam_shared.camera_days.timeline import (
    CameraDayError,
    load_uca,
    plan_camera_day,
    retime,
    survqa_entry,
)
from recallcam_shared.contracts.preparation import CameraDayMapping
from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg/FFprobe not installed")
TERMS = {
    "dataset": "ucf-crime",
    "name": "UCF-Crime videos",
    "url": "https://example.invalid/ucf",
    "licence": "fixture",
    "terms": "fixture terms",
    "checked_on": "2026-12-18",
}


def manifest(*names, **extra) -> FootageManifest:
    sources = [
        FootageSource(source_id=n, dataset="ucf-crime", path=f"clips/{n}.mp4", **extra)
        for n in names
    ]
    return FootageManifest(datasets=[TERMS], sources=sources)


def spec(*clips, start="2026-03-02T08:00:00", timezone="Africa/Tunis", **output) -> CameraDaySpec:
    return CameraDaySpec(
        camera_day_id="entrance-01",
        camera="entrance",
        viewpoint="Fixed camera facing a shop entrance",
        dataset="ucf-crime",
        timezone=timezone,
        start=datetime.fromisoformat(start),
        clips=list(clips),
        output={"frame_rate": 10, **output},
    )


# --- Manifest and specification ---------------------------------------------------


def test_repository_manifest_records_dataset_terms():
    data = FootageManifest.model_validate_json(DEFAULT_MANIFEST.read_text(encoding="utf-8"))
    assert {d.dataset for d in data.datasets} == {"ucf-crime", "uca", "citic-mtmc"}
    assert not data.terms("ucf-crime").redistribution_allowed


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"path": "/abs/clip.mp4"}, "relative POSIX path"),
        ({"path": "clips/../../x.mp4"}, "traversal"),
        ({"path": "C:/clip.mp4"}, "relative POSIX path"),
        ({"dataset": "other"}, "undeclared dataset"),
    ],
)
def test_manifest_rejects_unsafe_or_unknown_sources(change, message):
    source = {"source_id": "A", "dataset": "ucf-crime", "path": "clips/A.mp4"} | change
    with pytest.raises(ValidationError, match=message):
        FootageManifest(datasets=[TERMS], sources=[source])


def test_manifest_rejects_duplicate_sources():
    with pytest.raises(ValidationError, match="duplicate"):
        FootageManifest(datasets=[TERMS], sources=[manifest("A").sources[0]] * 2)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"timezone": "Mars/Base"}, "IANA time zone"),
        ({"start": "2026-03-02T08:00:00+01:00"}, "without an offset"),
        ({"width": 321}, "even"),
    ],
)
def test_specification_rejects_ambiguous_clock_or_format(options, message):
    with pytest.raises(ValidationError, match=message):
        spec({"source_id": "A"}, **options)


# --- Timeline -----------------------------------------------------------------------


def test_clips_are_placed_back_to_back_on_whole_frames():
    plan = plan_camera_day(
        spec({"source_id": "A"}, {"source_id": "B", "t_in": 2, "t_out": 6.55}),
        manifest("A", "B"),
        {"A": 10.57, "B": 30},
        allow_short=True,
    )
    assert [(c.frames, c.target_start, c.target_end) for c in plan.clips] == [
        (105, 0, 10.5),
        (45, 10.5, 15.0),
    ]
    assert plan.clips[1].t_out == pytest.approx(6.5)
    assert plan.duration == 15
    mappings = plan.mappings()
    for mapping in mappings:
        CameraDayMapping.model_validate_json(mapping.model_dump_json())
        assert mapping.camera_id == plan.camera_id
    assert mappings[1].target.t_start_abs.isoformat() == "2026-03-02T08:00:10.500000+01:00"
    assert mappings[1].source.t_start == 2


def test_identifiers_and_fingerprint_are_reproducible():
    def make(start="2026-03-02T08:00:00"):
        return plan_camera_day(
            spec({"source_id": "A"}, start=start), manifest("A"), {"A": 5}, allow_short=True
        )

    first, again = make(), make()
    assert first.mappings() == again.mappings()
    assert first.fingerprint() == again.fingerprint()
    assert make("2026-03-02T09:00:00").fingerprint() != first.fingerprint()


def test_camera_day_duration_must_be_two_to_eight_hours():
    with pytest.raises(CameraDayError, match="2 to 8 hours"):
        plan_camera_day(spec({"source_id": "A"}), manifest("A"), {"A": 3600})
    plan = plan_camera_day(
        spec({"source_id": "A"}, {"source_id": "B"}), manifest("A", "B"), {"A": 3600, "B": 3600}
    )
    assert plan.duration == 7200


@pytest.mark.parametrize(
    ("clips", "durations", "message"),
    [
        ([{"source_id": "A"}, {"source_id": "A"}], {"A": 5}, "appears twice"),
        ([{"source_id": "Z"}], {"Z": 5}, "not in the footage manifest"),
        ([{"source_id": "A"}], {}, "duration of A is unknown"),
        ([{"source_id": "A", "t_out": 9}], {"A": 5}, "ends before"),
        ([{"source_id": "A", "t_in": 4.95}], {"A": 5}, "no whole frame"),
    ],
)
def test_invalid_clip_lists_are_rejected(clips, durations, message):
    with pytest.raises(CameraDayError, match=message):
        plan_camera_day(spec(*clips), manifest("A"), durations, allow_short=True)


def test_elapsed_time_is_exact_across_a_daylight_saving_change():
    plan = plan_camera_day(
        spec({"source_id": "A"}, start="2026-03-29T01:30:00", timezone="Europe/Paris"),
        manifest("A"),
        {"A": 3600},
        allow_short=True,
    )
    # One real hour after 01:30 CET is 03:30 CEST.
    assert plan.absolute(3600).isoformat() == "2026-03-29T03:30:00+02:00"
    assert survqa_entry(plan)["end"] == "2026-03-29T03:30:00"
    with pytest.raises(CameraDayError, match="does not exist"):
        plan_camera_day(
            spec({"source_id": "A"}, start="2026-03-29T02:30:00", timezone="Europe/Paris"),
            manifest("A"),
            {"A": 10},
            allow_short=True,
        )


def test_annotations_are_retimed_clipped_and_sorted():
    plan = plan_camera_day(
        spec({"source_id": "A"}, {"source_id": "B", "t_in": 2, "t_out": 6}),
        manifest("A", "B"),
        {"A": 10, "B": 30},
        allow_short=True,
    )
    uca = {
        "B": {
            "duration": 30,
            "timestamps": [[1, 3], [4, 5], [7, 9]],
            "sentences": [" b1", "b2", "b3"],
        },
        "A": {"duration": 10, "timestamps": [[3.4, 7.4]], "sentences": ["a1"]},
        "Other": {"duration": 5, "timestamps": [[0, 1]], "sentences": ["x"]},
    }  # fmt: skip
    rows = retime(plan, load_uca(uca), "uca")
    assert [(r["source_id"], r["t_start"], r["t_end"], r["clipped"], r["text"]) for r in rows] == [
        ("A", 3.4, 7.4, False, "a1"),
        ("B", 10, 11, True, "b1"),  # source 1-3 s clipped to the 2 s trim start
        ("B", 12, 13, False, "b2"),
    ]
    assert rows[1]["t_start_abs"] == "2026-03-02T08:00:10+01:00"


def test_uca_entries_must_pair_timestamps_with_sentences():
    with pytest.raises(CameraDayError, match="unpaired"):
        load_uca({"A": {"timestamps": [[0, 1]], "sentences": []}})


def test_survqa_entry_matches_the_r15_manifest_format():
    plan = plan_camera_day(
        spec({"source_id": "A"}, {"source_id": "B"}), manifest("A", "B"), {"A": 3600, "B": 7200}
    )
    assert survqa_entry(plan) == {
        "id": "entrance-01",
        "camera": "entrance",
        "dataset": "ucf-crime",
        "timezone": "Africa/Tunis",
        "start": "2026-03-02T08:00:00",
        "end": "2026-03-02T11:00:00",
        "simulated_timeline": True,
        "sources": ["A", "B"],
        "split": None,
    }


def test_check_command_reports_targets_and_clip_reuse(tmp_path, capsys):
    data = manifest("A", "B", "C", duration_seconds=3 * 3600)
    path = tmp_path / "manifest.json"
    path.write_text(data.model_dump_json(), encoding="utf-8")
    specs = tmp_path / "specs"
    specs.mkdir()
    for name, clips in {"day-1": ["A"], "day-2": ["B"]}.items():
        day = spec(*[{"source_id": c} for c in clips]).model_copy(update={"camera_day_id": name})
        (specs / f"{name}.json").write_text(day.model_dump_json(), encoding="utf-8")
    assert main(["--manifest", str(path), "check", "--specs", str(specs)]) == 0
    out = capsys.readouterr().out
    assert "2 valid camera-days, 6.0 h" in out and "target is not met" in out
    reuse = spec({"source_id": "A"}).model_copy(update={"camera_day_id": "day-3"})
    (specs / "day-3.json").write_text(reuse.model_dump_json(), encoding="utf-8")
    assert main(["--manifest", str(path), "check", "--specs", str(specs)]) == 1
    assert "A is used by 2 camera-days" in capsys.readouterr().out


# --- Build with FFmpeg ----------------------------------------------------------------


def colour_clip(path: Path, colour: str, *, rate: str, size: str, seconds: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi",
            "-i", f"color=c={colour}:size={size}:rate={rate}", "-t", str(seconds),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


def mean_rgb(video: Path, t: float) -> tuple[int, int, int]:
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
            "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout  # fmt: skip
    return tuple(raw[:3])


@pytest.fixture
def footage(tmp_path):
    root = tmp_path / "footage"
    colour_clip(root / "clips/A.mp4", "red", rate="25", size="640x360", seconds=6)
    colour_clip(root / "clips/B.mp4", "blue", rate="30000/1001", size="320x240", seconds=5)
    return root


@needs_ffmpeg
def test_build_writes_an_exact_reproducible_camera_day(tmp_path, footage):
    settings = Settings(_env_file=None)
    data = manifest("A", "B")
    data = data.model_copy(
        update={
            "sources": [
                s.model_copy(update={"sha256": sha256_file(footage / s.path)}) for s in data.sources
            ]
        }
    )
    day = spec({"source_id": "A", "t_in": 1}, {"source_id": "B", "t_out": 3})
    durations = probe_sources(data, ["A", "B"], footage, settings)
    plan = plan_camera_day(day, data, durations, allow_short=True)
    uca = {"B": {"duration": 5, "timestamps": [[0.5, 2.5]], "sentences": ["A person walks."]}}
    folder = build_camera_day(plan, data, footage, tmp_path / "out", settings, uca=uca)

    video = folder / "entrance-01.mp4"
    assert count_frames(video, settings) == plan.frames == 80
    info = probe_video(video, settings)
    assert (info.width, info.height, info.frame_rate) == (320, 240, 10)
    assert info.duration == pytest.approx(8.0, abs=0.1)
    # Order and boundaries: red for the first 5 s, blue afterwards.
    red, blue = mean_rgb(video, 2.0), mean_rgb(video, 6.5)
    assert red[0] > 200 and red[2] < 60 and blue[2] > 200 and blue[0] < 60

    timeline = json.loads((folder / "timeline.json").read_text())
    assert timeline["start_abs"] == "2026-03-02T08:00:00+01:00"
    assert timeline["end_abs"] == "2026-03-02T08:00:08+01:00"
    assert timeline["video"]["sha256"] == sha256_file(video)
    for mapping in timeline["mappings"]:
        CameraDayMapping.model_validate(mapping)
    annotations = [json.loads(line) for line in (folder / "annotations.jsonl").open()]
    assert [(a["t_start"], a["t_end"]) for a in annotations] == [(5.5, 7.5)]
    assert json.loads((folder / "survqa.json").read_text())["sources"] == ["A", "B"]
    assert not list(folder.glob(".segments-*"))

    again = build_camera_day(plan, data, footage, tmp_path / "again", settings, uca=uca)
    assert sha256_file(again / "entrance-01.mp4") == timeline["video"]["sha256"]
    assert (again / "timeline.json").read_text() == (folder / "timeline.json").read_text()


@needs_ffmpeg
def test_changed_or_missing_footage_is_rejected(tmp_path, footage):
    settings = Settings(_env_file=None)
    with pytest.raises(CameraDayError, match="SHA-256"):
        probe_sources(manifest("A", sha256="0" * 64), ["A"], footage, settings)
    with pytest.raises(CameraDayError, match="missing"):
        probe_sources(manifest("Q"), ["Q"], footage, settings)
    outside = FootageSource.model_construct(
        source_id="A", dataset="ucf-crime", path="../outside.mp4", sha256=None
    )  # bypasses validation, as a hand-edited manifest could
    with pytest.raises(CameraDayError, match="escapes"):
        probe_sources(
            manifest("A").model_copy(update={"sources": [outside]}), ["A"], footage, settings
        )


@needs_ffmpeg
def test_scan_records_local_sources_with_checksums(tmp_path, footage, capsys):
    path = tmp_path / "manifest.json"
    path.write_text(FootageManifest(datasets=[TERMS]).model_dump_json(), encoding="utf-8")
    uca = tmp_path / "uca.json"
    uca.write_text(json.dumps({"B": {}}), encoding="utf-8")
    code = main(
        ["--manifest", str(path), "scan", "--dataset", "ucf-crime",
         "--footage-root", str(footage), "--uca", str(uca)]
    )  # fmt: skip
    assert code == 0
    data = FootageManifest.model_validate_json(path.read_text(encoding="utf-8"))
    assert [(s.source_id, s.path, s.annotations) for s in data.sources] == [
        ("A", "clips/A.mp4", []),
        ("B", "clips/B.mp4", ["uca"]),
    ]
    assert data.sources[0].sha256 == sha256_file(footage / "clips/A.mp4")
    assert data.sources[0].duration_seconds == pytest.approx(6, abs=0.1)
    assert "2 sources recorded (2 new, 0 unreadable)" in capsys.readouterr().out


def test_survqa_end_is_whole_seconds_of_the_local_clock():
    plan = plan_camera_day(
        spec({"source_id": "A"}), manifest("A"), {"A": 7200.05}, allow_short=False
    )
    assert (
        survqa_entry(plan)["end"] == (datetime(2026, 3, 2, 8) + timedelta(seconds=7200)).isoformat()
    )


def scan_into(tmp_path, root, *options):
    path = tmp_path / "manifest.json"
    path.write_text(FootageManifest(datasets=[TERMS]).model_dump_json(), encoding="utf-8")
    command = ["--manifest", str(path), "scan", "--dataset", "ucf-crime",
               "--footage-root", str(root), *options]  # fmt: skip
    return main(command), path


@needs_ffmpeg
def test_scan_refuses_two_files_with_the_same_name(tmp_path, capsys):
    root = tmp_path / "footage"
    colour_clip(root / "capture1/HallWide.mp4", "red", rate="25", size="160x90", seconds=2)
    colour_clip(root / "capture2/HallWide.mp4", "blue", rate="25", size="160x90", seconds=2)
    code, path = scan_into(tmp_path, root)
    out = capsys.readouterr().out
    assert code == 2
    assert "duplicate source ID HallWide: capture1/HallWide.mp4, capture2/HallWide.mp4" in out
    assert "--name-from path" in out
    assert FootageManifest.model_validate_json(path.read_text(encoding="utf-8")).sources == []


@needs_ffmpeg
def test_scan_can_name_sources_from_their_folders(tmp_path):
    root = tmp_path / "footage"
    for capture, colour in (("capture1", "red"), ("capture2", "blue")):
        colour_clip(root / capture / "HallWide.mp4", colour, rate="25", size="160x90", seconds=2)
    colour_clip(root / "PC.mp4", "green", rate="25", size="160x90", seconds=2)
    code, path = scan_into(tmp_path, root, "--name-from", "path")
    assert code == 0
    data = FootageManifest.model_validate_json(path.read_text(encoding="utf-8"))
    assert [(s.source_id, s.path) for s in data.sources] == [
        ("PC", "PC.mp4"),
        ("capture1-HallWide", "capture1/HallWide.mp4"),
        ("capture2-HallWide", "capture2/HallWide.mp4"),
    ]
    assert data.sources[1].sha256 != data.sources[2].sha256


@needs_ffmpeg
def test_scan_reports_a_name_that_is_not_a_valid_source_id(tmp_path, capsys):
    root = tmp_path / "footage"
    colour_clip(root / "bad name.mp4", "red", rate="25", size="160x90", seconds=2)
    code, path = scan_into(tmp_path, root)
    assert code == 1
    assert "unusable name: bad name.mp4" in capsys.readouterr().out
