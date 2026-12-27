"""R01 query contract 1.0 checks; synthetic fixtures only, no planner or index runs."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from recallcam_shared.contracts.answer import Answer
from recallcam_shared.contracts.query import (
    GroundedMoment,
    QueryPlan,
    QueryRejection,
    RankedResults,
)

FIXTURES = Path(__file__).with_name("fixtures")


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("model", "name"),
    [
        (QueryPlan, "query_plan"),
        (QueryRejection, "query_rejection"),
        (RankedResults, "ranked_results"),
        (GroundedMoment, "grounded_moment"),
        (Answer, "answer"),
    ],
)
def test_fixture_round_trip(model, name):
    data = load(name)
    record = model.model_validate(data)
    assert json.loads(record.model_dump_json(exclude_none=True)) == _without_none(data)


def _without_none(value):
    if isinstance(value, dict):
        return {k: _without_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_without_none(v) for v in value]
    return value


@pytest.mark.parametrize(
    "change",
    [
        dict(question_type="Q2"),  # counting needs aggregation=count
        dict(aggregation="count"),  # Q1 with count
        dict(camera_ids=["22222222-2222-4222-8222-222222222222"] * 2),
        dict(language="de"),
        dict(unknown_field=True),
        dict(subjects=[{"class": "car", "upper_colour": "red"}]),
        dict(subjects=[{"class": "person", "carried": [{"class": "car"}]}]),
        dict(subjects=[], event_types=[], search_text=None),
    ],
)
def test_invalid_plan(change):
    with pytest.raises(ValidationError):
        QueryPlan.model_validate(load("query_plan") | change)


@pytest.mark.parametrize(
    "time_change",
    [
        dict(timezone="Mars/Olympus"),
        dict(t_end_abs="2026-12-17T06:00:00+01:00"),
        dict(t_start_abs="2026-12-17T06:00:00"),
    ],
)
def test_invalid_time_range(time_change):
    data = load("query_plan")
    data["time_range"] |= time_change
    with pytest.raises(ValidationError):
        QueryPlan.model_validate(data)


def test_summary_needs_time_range():
    data = load("query_plan") | dict(question_type="Q3", aggregation="summary", time_range=None)
    with pytest.raises(ValidationError):
        QueryPlan.model_validate(data)


def test_sensitive_rejection_is_not_retryable():
    with pytest.raises(ValidationError):
        QueryRejection.model_validate(load("query_rejection") | dict(retryable=True))


def _results():
    return deepcopy(load("ranked_results"))


def test_count_belongs_to_counting_results_and_may_be_unknown():
    data = _results()
    data["count"] = 1
    with pytest.raises(ValidationError):  # not a counting plan
        RankedResults.model_validate(data)
    data["plan"] |= dict(question_type="Q2", aggregation="count")
    assert RankedResults.model_validate(data).count == 1
    # No camera in scope can record the planned events: unknown, not zero (R05).
    assert RankedResults.model_validate(data | {"count": None}).count is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["candidates"][0].update(rank=2),
        lambda d: d["candidates"][0]["found_by"].append(d["candidates"][0]["found_by"][0]),
        lambda d: d["candidates"][0].update(found_by=[]),
        lambda d: d["candidates"][0].update(video_id="66666666-6666-4666-8666-666666666666"),
        lambda d: d["candidates"][0].update(t_end=11),
        lambda d: d["plan"].update(camera_ids=["66666666-6666-4666-8666-666666666666"]),
        lambda d: d["plan"]["time_range"].update(t_end_abs="2026-12-17T10:00:05+01:00"),
        lambda d: d["candidates"][0]["clip"].update(t_end_abs="2026-12-17T10:00:09+01:00"),
    ],
)
def test_invalid_results(mutate):
    data = _results()
    mutate(data)
    with pytest.raises(ValidationError):
        RankedResults.model_validate(data)


def test_candidates_sorted_by_score():
    data = _results()
    second = deepcopy(data["candidates"][0])
    second.update(candidate_id="88888888-8888-4888-8888-888888888882", rank=2, score=0.5)
    data["candidates"].append(second)
    with pytest.raises(ValidationError):
        RankedResults.model_validate(data)
    data["candidates"][1]["score"] = 0.01
    assert len(RankedResults.model_validate(data).candidates) == 2


@pytest.mark.parametrize(
    "change",
    [
        dict(offset_start=1),
        dict(score=1.5),
        dict(method="zero_shot"),
        dict(
            t_start=9,
            t_end=12,
            t_start_abs="2026-12-17T10:00:09+01:00",
            t_end_abs="2026-12-17T10:00:12+01:00",
            offset_start=9,
            offset_end=12,
        ),
    ],
)
def test_invalid_moment(change):
    with pytest.raises(ValidationError):
        GroundedMoment.model_validate(load("grounded_moment") | change)


# --- answer (frozen with Ons, R08/R11) ----------------------------------------


def _answer():
    return deepcopy(load("answer"))


def test_every_query_record_is_version_one():
    for name in ("query_plan", "query_rejection", "ranked_results", "grounded_moment", "answer"):
        assert load(name)["schema_version"] == "1.0"
    with pytest.raises(ValidationError):
        Answer.model_validate(_answer() | {"schema_version": "0.1"})


def test_citation_keeps_its_r05_candidate():
    answer = Answer.model_validate(_answer())
    ranked = RankedResults.model_validate(load("ranked_results"))
    assert answer.citations[0].candidate_id == ranked.candidates[0].candidate_id
    data = _answer()
    del data["citations"][0]["candidate_id"]  # found without R05, e.g. a summary
    assert Answer.model_validate(data).citations[0].candidate_id is None


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        (dict(count=None), False),  # an answered count needs its number
        (dict(status="NOT_FOUND", text="Rien.", citations=[], count=3), False),
        (dict(status="NOT_FOUND", text="Rien.", citations=[], count=0), True),
        (dict(status="NOT_FOUND", text="Rien.", citations=[], count=None), True),
        (dict(status="FAILED", text="Erreur.", citations=[], failure="LLM_ERROR"), True),
    ],
)
def test_counting_answer_count(change, valid):
    data = _answer() | change
    if valid:
        assert Answer.model_validate(data).count == change.get("count", 1)
    else:
        with pytest.raises(ValidationError):
            Answer.model_validate(data)


def test_count_only_for_counting_plans():
    data = _answer()
    data["plan"] |= dict(question_type="Q1", aggregation="none")
    with pytest.raises(ValidationError, match="count is only for counting plans"):
        Answer.model_validate(data)
    data["count"] = None
    assert Answer.model_validate(data).count is None
