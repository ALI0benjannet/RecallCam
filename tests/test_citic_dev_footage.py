"""CITIC-MTMC development camera-days: committed specs, P05 planning, sync and SurvQA records."""

import json
from pathlib import Path

import pytest

from recallcam_shared.camera_days.__main__ import load_manifest, load_spec
from recallcam_shared.camera_days.timeline import CameraDayError, plan_camera_day

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "configs" / "footage" / "citic-dev"
SURVQA = ROOT / "configs" / "evaluation" / "survqa" / "manifest.json"


def plans():
    manifest = load_manifest(FOLDER / "manifest.json")
    durations = {s.source_id: s.duration_seconds for s in manifest.sources}
    specs = [load_spec(p) for p in sorted((FOLDER / "camera_days").glob("*.json"))]
    return manifest, [plan_camera_day(s, manifest, durations, allow_short=True) for s in specs]


def test_specs_plan_with_the_p05_tool_as_synchronized_development_days():
    manifest, planned = plans()
    assert {p.spec.camera_day_id for p in planned} == {
        f"citic-dev-{c}" for c in ("hallwide", "hallseg", "pc", "pf", "showroom")
    }
    # Same start, same clip placement: the five cameras stay synchronized for Q5 questions.
    placements = {tuple((c.target_start, c.target_end) for c in p.clips) for p in planned}
    assert len(placements) == 1
    assert {p.spec.start for p in planned} == {planned[0].spec.start}
    assert planned[0].duration == pytest.approx((4318 + 4941 + 4094) / 25)
    # Each source clip belongs to exactly one camera-day, so SurvQA splits stay apart.
    used = [c.source.source_id for p in planned for c in p.clips]
    assert len(used) == len(set(used)) == len(manifest.sources) == 15


def test_development_days_are_refused_as_benchmark_days():
    manifest, planned = plans()
    durations = {s.source_id: s.duration_seconds for s in manifest.sources}
    with pytest.raises(CameraDayError):
        plan_camera_day(planned[0].spec, manifest, durations)  # under 2 h without allow_short


def test_terms_match_the_committed_p05_manifest():
    local = json.loads((FOLDER / "manifest.json").read_text(encoding="utf-8"))
    committed = json.loads((ROOT / "configs/footage/manifest.json").read_text(encoding="utf-8"))
    citic = next(d for d in committed["datasets"] if d["dataset"] == "citic-mtmc")
    assert local["datasets"] == [citic]


def test_survqa_camera_days_match_the_specs():
    _, planned = plans()
    by_id = {p.spec.camera_day_id: p for p in planned}
    for day in json.loads(SURVQA.read_text(encoding="utf-8"))["camera_days"]:
        if not day["id"].startswith("citic-dev-"):
            continue
        plan = by_id[day["id"]]
        assert day["camera"] == plan.spec.camera and day["dataset"] == "citic-mtmc"
        assert day["start"] == plan.spec.start.isoformat()
        assert day["sources"] == [c.source.source_id for c in plan.clips]
        assert day["split"] is None  # development footage stays out of the splits
