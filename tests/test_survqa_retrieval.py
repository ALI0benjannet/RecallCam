"""R16 retrieval on SurvQA items: planning like the chat, camera-aware relevance, scores."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from recallcam_backend.query.evaluation.retrieval_eval import RetrievalCase, is_relevant
from recallcam_backend.query.evaluation.survqa_retrieval import (
    case_for,
    evaluate_items,
    plan_item,
    report,
    retrieval_items,
)
from recallcam_backend.query.planner import CameraInfo, QueryPlanner
from recallcam_shared.contracts.query import QueryPlan

MADRID = ZoneInfo("Europe/Madrid")
PC = UUID("99999999-9999-4999-8999-0000000000a1")
HALL = UUID("99999999-9999-4999-8999-0000000000a2")
CAMERA_IDS = {"citic-pc": PC, "citic-hallwide": HALL}
CAMERAS = {
    PC: CameraInfo("citic-pc", "Europe/Madrid"),
    HALL: CameraInfo("HallWide", "Europe/Madrid"),
}


def at(clock: str) -> datetime:
    return datetime.fromisoformat(f"2021-10-06T{clock}").replace(tzinfo=MADRID)


ITEM = {  # as `survqa export --split development --unreviewed` writes it
    "id": "boutheina-001",
    "question": "When did the person dressed in black first walk along the passageway?",
    "language": "en",
    "type": "Q1",
    "cameras": ["citic-pc"],
    "asked_at": at("22:08:54").isoformat(),
    "period": {"start": at("22:00:00").isoformat(), "end": at("22:08:54").isoformat()},
    "answerable": True,
    "evidence": [
        {
            "camera": "citic-pc",
            "start": at("22:00:22").isoformat(),
            "end": at("22:00:38").isoformat(),
        }
    ],
    "reviewed": False,
}


class Scripted:
    def __init__(self, reply: dict):
        self.reply = reply
        self.prompts: list = []

    def complete_json(self, system: str, user: str, json_schema: dict) -> dict:
        self.prompts.append(user)
        return json.dumps(self.reply)


def draft(**fields) -> dict:
    base = {
        "question_type": "Q1",
        "aggregation": "none",
        "camera_ids": [],
        "time_expression": None,
        "subjects": [{"class": "person", "upper_colour": "black"}],
        "event_types": [],
        "actions": ["walks along the passageway"],
        "search_text": "person in black walking along the passageway",
        "follows_previous": False,
    }
    return base | fields


def candidate(rank: int, camera: UUID, start: str, end: str):
    return SimpleNamespace(
        rank=rank,
        score=1.0 / rank,
        clip=SimpleNamespace(camera_id=camera, chunk_ids=[]),
        t_start_abs=at(start),
        t_end_abs=at(end),
    )


def test_plan_uses_the_camera_day_cameras_and_period():
    llm = Scripted(draft())
    plan = plan_item(QueryPlanner(llm), ITEM, CAMERA_IDS, CAMERAS, "Africa/Tunis")
    assert isinstance(plan, QueryPlan)
    assert plan.camera_ids == [PC]  # the plan named none: the question's camera
    assert plan.time_range.t_start_abs == at("22:00:00")
    assert plan.time_range.t_end_abs == at("22:08:55")  # the last second included
    assert "HallWide" not in llm.prompts[0]  # the planner only sees the question's camera


def test_plan_time_is_limited_to_the_camera_day_and_refusals_are_reported():
    late = plan_item(
        QueryPlanner(Scripted(draft(time_expression="after 22:05"))),
        ITEM,
        CAMERA_IDS,
        CAMERAS,
        "Africa/Tunis",
    )
    assert late.time_range.t_start_abs == at("22:05:00")
    assert late.time_range.t_end_abs == at("22:08:55")
    refused = plan_item(
        QueryPlanner(Scripted(draft(time_expression="il y a longtemps"))),
        ITEM,
        CAMERA_IDS,
        CAMERAS,
        "Africa/Tunis",
    )
    assert refused == "UNRESOLVED_TIME"


def test_a_clip_of_another_camera_at_the_same_time_is_not_relevant():
    case = case_for(ITEM, CAMERA_IDS, None)
    assert is_relevant(candidate(1, PC, "22:00:30", "22:00:40"), case)
    assert not is_relevant(candidate(1, HALL, "22:00:30", "22:00:40"), case)
    assert not is_relevant(candidate(1, PC, "22:01:00", "22:01:10"), case)
    unlabelled = RetrievalCase("x", None, relevant_windows=((at("22:00:22"), at("22:00:38")),))
    assert is_relevant(candidate(1, HALL, "22:00:30", "22:00:40"), unlabelled)  # old behaviour


def test_scores_count_a_refused_question_as_a_miss():
    second = ITEM | {"id": "boutheina-002"}
    third = ITEM | {"id": "boutheina-003", "answerable": False, "evidence": []}
    plans = {"boutheina-001": "plan", "boutheina-002": "UNRESOLVED_TIME", "boutheina-003": "plan"}
    ranked = {
        "boutheina-001": [
            candidate(1, HALL, "22:00:30", "22:00:40"),  # right time, wrong camera
            candidate(2, PC, "22:00:30", "22:00:40"),
        ],
        "boutheina-003": [],
    }

    def plan_for(item):
        return plans[item["id"]] if plans[item["id"]] != "plan" else draft_plan()

    def draft_plan():
        return QueryPlanner(Scripted(draft())).plan("q", _context())

    metrics, results = evaluate_items(
        [ITEM, second, third],
        plan_for=plan_for,
        rank=lambda case: SimpleNamespace(candidates=ranked[case.case_id], low_confidence=False),
        camera_ids=CAMERA_IDS,
        camera_name=lambda cid: CAMERAS[cid].name,
    )
    assert metrics["answerable"] == 2 and metrics["unanswerable"] == 1
    assert metrics["Recall@1"] == 0 and metrics["Recall@5"] == 50.0  # 001 at rank 2, 002 refused
    assert metrics["MRR"] == 25.0
    assert metrics["unanswerable_flagged"] == 100.0  # nothing returned for 003
    body = report(metrics, results, [ITEM, second, third])
    assert body["cases"][1]["plan_error"] == "UNRESOLVED_TIME"
    assert [c["relevant"] for c in body["cases"][0]["top"]] == [False, True]


def _context():
    from recallcam_backend.query.planner import PlanningContext

    return PlanningContext(now=at("22:08:54"), default_timezone="Europe/Madrid", cameras=CAMERAS)


def test_unknown_camera_in_the_evidence_is_refused():
    with pytest.raises(KeyError):
        case_for(
            ITEM
            | {
                "evidence": [
                    {
                        "camera": "x",
                        "start": at("22:00:00").isoformat(),
                        "end": (at("22:00:00") + timedelta(seconds=5)).isoformat(),
                    }
                ]
            },
            CAMERA_IDS,
            None,
        )


def test_summaries_and_other_cameras_are_left_out():
    summary = ITEM | {"id": "s", "type": "Q3"}
    hall = ITEM | {"id": "h", "cameras": ["citic-hallwide"]}
    kept, skipped = retrieval_items([ITEM, summary, hall], {"citic-pc"})
    assert [i["id"] for i in kept] == ["boutheina-001"]
    assert skipped["s"].startswith("Q3 summary") and skipped["h"] == "camera not in the app"


# --- saved plans and ablations ------------------------------------------------


def test_saved_plans_round_trip_with_refusals(tmp_path):
    from recallcam_backend.query.evaluation.survqa_retrieval import load_plans, save_plans

    plan = QueryPlan.model_validate(
        {
            "schema_version": "1.0",
            "producer_version": "test",
            "language": "en",
            "question": ITEM["question"],
            "question_type": "Q1",
            "search_text": "person in black walking along the passageway",
        }
    )
    path = tmp_path / "plans.json"
    save_plans(path, {"a": plan, "b": "SENSITIVE_ATTRIBUTE"})
    loaded = load_plans(path)
    assert loaded["a"] == plan and loaded["b"] == "SENSITIVE_ATTRIBUTE"


def test_weights_and_ablations():
    from recallcam_backend.query.evaluation.survqa_retrieval import ABLATIONS, parse_weights
    from recallcam_shared.contracts.query import Retriever

    assert parse_weights(["bm25=0.5", "dense_visual=0"]) == {
        Retriever.BM25: 0.5,
        Retriever.DENSE_VISUAL: 0.0,
    }
    with pytest.raises(ValueError, match="RETRIEVER=WEIGHT"):
        parse_weights(["colour=1"])
    assert ABLATIONS["all"] == {}
    assert ABLATIONS["without bm25"] == {Retriever.BM25: 0.0}
    assert len(ABLATIONS) == 1 + len(Retriever)


def test_ablation_needs_saved_plans():
    from recallcam_backend.query.evaluation.survqa_retrieval import main

    with pytest.raises(SystemExit):
        main(["--user", "a@b.c", "--ablate"])
