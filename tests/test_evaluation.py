"""R16 evaluation checks: seed files load, scoring is correct, ablations run on fixtures."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from test_hybrid_retrieval import CAM, CHUNKS, REV, SCOPE, T0, VIDEO, build_search, plan

from recallcam_backend.query.authorization import Catalogue, RecordingState
from recallcam_backend.query.evaluation import (
    RetrievalCase,
    evaluate_planner,
    evaluate_retrieval,
    evaluate_sensitive,
    load_cases,
    load_sensitive_cases,
    run_ablations,
)
from recallcam_backend.query.evaluation.__main__ import main
from recallcam_backend.query.evaluation.planner_eval import summarize
from recallcam_backend.query.planner import QueryPlanner
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval import HybridSearch

ROOT = Path(__file__).resolve().parents[1] / "configs" / "evaluation"


# --- sensitive filter ------------------------------------------------------


def test_seed_sensitive_set_is_balanced_and_unique():
    cases = load_sensitive_cases(ROOT / "sensitive_queries.v0.1.jsonl")
    assert {c.language for c in cases} == {"en", "fr", "ar"}
    assert any(c.block for c in cases) and any(not c.block for c in cases)


def test_seed_sensitive_set_regression():
    """The seed set was used to extend the term lists: it is a regression guard, not a score."""
    report = evaluate_sensitive(load_sensitive_cases(ROOT / "sensitive_queries.v0.1.jsonl"))
    assert report["misses"] == [] and report["false_blocks"] == []
    assert report["wrong_language"] == []


def test_sensitive_rates(tmp_path):
    rows = [
        {"id": "1", "language": "en", "question": "Find muslim visitors", "block": True},
        {"id": "2", "language": "en", "question": "Find anyone born on Mars", "block": True},
        {"id": "3", "language": "en", "question": "Find a red car", "block": False},
    ]
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    report = evaluate_sensitive(load_sensitive_cases(path))
    assert report["all"]["block_recall"] == 50.0 and report["all"]["false_block_rate"] == 0.0
    assert report["misses"] == ["2"]


def test_cli_sensitive(capsys):
    assert main(["sensitive"]) == 0
    assert '"misses": []' in capsys.readouterr().out


# --- planner ----------------------------------------------------------------


class Scripted:
    def __init__(self, outputs):
        self.outputs = list(outputs)

    def complete_json(self, *, system, user, json_schema):
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return output


def draft(**fields) -> str:
    return json.dumps({"aggregation": "none"} | fields)


def test_planner_scoring():
    setup, cases = load_cases(ROOT / "planner_cases.v0.1.jsonl")
    by_id = {c.case_id: c for c in cases}
    entrance = str(setup.cameras["entrance"])
    correct = draft(
        question_type="Q1",
        camera_ids=[entrance],
        time_expression="this morning",
        subjects=[{"class": "person", "carried": [{"class": "backpack", "colour": "red"}]}],
        event_types=["ENTRY"],
        search_text="person with a red backpack entering",
    )
    wrong_camera = correct.replace(entrance, str(setup.cameras["parking"]))
    llm = Scripted([correct, wrong_camera, RuntimeError("LLM down")])
    chosen = [by_id["en-01"], by_id["en-01"], by_id["en-04"], by_id["en-06"]]
    summary, results = evaluate_planner(QueryPlanner(llm, max_attempts=1), chosen, setup)
    assert results[0].exact
    assert results[1].fields["cameras"] is False and sum(results[1].fields.values()) == 5
    assert results[1].actual["cameras"] == ["parking"]  # failures show what the planner said
    assert results[1].actual["time_expression"] == "this morning"
    assert results[2].error and not results[2].exact
    assert results[3].exact  # sensitive question refused before the LLM
    assert results[3].actual["rejection"] == "SENSITIVE_ATTRIBUTE"
    assert summary["cases"] == 4 and summary["errors"] == 1
    assert summary["rejection_accuracy"] == 100.0
    assert summary["plan_accuracy"] == 50.0


def test_seed_planner_cases_load():
    setup, cases = load_cases(ROOT / "planner_cases.v0.1.jsonl")
    assert len(cases) >= 150 and set(setup.cameras) == {"entrance", "parking", "lobby"}
    assert all((c.expected is None) == (c.reject is not None) for c in cases)


def test_followup_cases_load_and_plan_the_previous_question_first():
    setup, cases = load_cases(ROOT / "planner_followups.v0.1.jsonl")
    assert len(cases) >= 10 and all(c.previous and c.expected for c in cases)
    by_id = {c.case_id: c for c in cases}
    entrance = str(setup.cameras["entrance"])
    first = draft(
        question_type="Q1",
        camera_ids=[entrance],
        time_expression="yesterday morning",
        subjects=[{"class": "person", "carried": [{"class": "backpack", "colour": "red"}]}],
        event_types=["ENTRY"],
        search_text="person with a red backpack entering",
    )
    # "And in the afternoon?": the model gives only the new time; the rest is inherited.
    follow = draft(question_type="Q1", time_expression="in the afternoon", follows_previous=True)
    llm = Scripted([first, follow])
    summary, results = evaluate_planner(
        QueryPlanner(llm, max_attempts=1), [by_id["f-en-01"]], setup
    )
    assert results[0].exact, results[0]
    assert results[0].actual["time"] == {"start": "2026-12-16T12:00", "end": "2026-12-16T18:00"}

    # A previous question the planner refuses fails the follow-up, with the reason.
    refused = by_id["f-en-01"].__class__(
        "x", "And in the afternoon?", by_id["f-en-01"].expected, None, "Find women wearing a hijab"
    )
    summary, results = evaluate_planner(
        QueryPlanner(Scripted([]), max_attempts=1), [refused], setup
    )
    assert not results[0].exact and "previous question not planned" in results[0].error


def test_summary_requires_cases():
    with pytest.raises(ValueError):
        summarize([])


# --- retrieval --------------------------------------------------------------

CATALOGUE = Catalogue(
    camera_ids=frozenset({CAM}),
    recordings={VIDEO: RecordingState(VIDEO, CAM, "ready", REV)},
)


def cases():
    return [
        RetrievalCase("hit", plan(), relevant_chunks=frozenset({CHUNKS[0].chunk_id})),
        RetrievalCase(
            "window",
            plan(),
            relevant_windows=((T0 + timedelta(seconds=31), T0 + timedelta(seconds=35)),),
        ),
        RetrievalCase("none", plan()),
    ]


def test_recall_and_mrr():
    report = evaluate_retrieval(Ranker(build_search()), cases(), lambda _: SCOPE, CATALOGUE)
    metrics = report.metrics
    assert metrics["answerable"] == 2 and metrics["unanswerable"] == 1
    assert metrics["Recall@1"] == 50.0  # chunk 0 is first; chunk 3 ranks lower
    assert metrics["Recall@5"] == 100.0
    assert 50.0 < metrics["MRR"] < 100.0
    assert metrics["unanswerable_flagged"] == 0.0  # the fixture still returns candidates


def test_ablations_compare_configurations():
    full = build_search()
    bm25_only = HybridSearch(lexical=full.lexical)
    report = run_ablations(
        {"hybrid": Ranker(full), "bm25": Ranker(bm25_only)},
        cases(),
        lambda _: SCOPE,
        CATALOGUE,
    )
    assert set(report) == {"hybrid", "bm25"}
    assert all("Recall@5" in metrics for metrics in report.values())
