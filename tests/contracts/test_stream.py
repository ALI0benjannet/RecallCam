"""R01/R12 stream events 1.0: the fixture and every consistency rule. Synthetic data only."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from recallcam_backend.query.agent import AgentStep
from recallcam_backend.query.tools.toolkit import Toolkit
from recallcam_shared.contracts.stream import (
    STREAM_EVENT,
    TOOL_KEYS,
    PublicAnswer,
    Step,
    validate_stream,
)

FIXTURE = Path(__file__).with_name("fixtures") / "stream.jsonl"


def stream() -> list[dict]:
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]


def changed(index: int, **fields) -> list[dict]:
    events = stream()
    events[index] |= fields
    return events


def test_fixture_is_a_valid_stream_and_round_trips():
    events = stream()
    checked = validate_stream(events)
    assert [json.loads(e.model_dump_json()) for e in checked] == events


def test_the_public_answer_never_carries_the_audit_trace():
    answer = stream()[-1]["answer"]
    assert "tool_calls" not in json.loads(PublicAnswer.model_validate(answer).model_dump_json())
    trace = [{"name": "query_events", "arguments": "{}", "outcome": "OK", "latency_ms": 1}]
    with pytest.raises(ValidationError):
        PublicAnswer.model_validate(answer | {"tool_calls": trace})


@pytest.mark.parametrize(
    ("event", "why"),
    [
        ({"type": "progress", "step": "thinking"}, "unknown step"),
        (
            {"type": "tool", "call_id": "a", "tool": "search", "state": "running", "found": 0},
            "found while running",
        ),
        (
            {"type": "tool", "call_id": "a", "tool": "search", "state": "completed"},
            "completed without found",
        ),
        ({"type": "tool", "call_id": "a", "tool": "sql", "state": "running"}, "unknown tool key"),
        (
            {"type": "tool", "call_id": "a", "label": "Searching", "state": "running"},
            "old label field",
        ),
        (
            {"type": "text", "version": 1, "delta": "x [c1].", "citations": ["c1", "c1"]},
            "duplicate",
        ),
        ({"type": "text", "version": 1, "delta": "x [c1].", "citations": ["clip1"]}, "format"),
        ({"type": "text", "version": 1, "delta": "x [c1].", "citations": []}, "missing marker"),
        ({"type": "reset", "version": 1}, "reset to the first version"),
        ({"type": "error", "message": "x"}, "error without code"),
        ({"type": "error", "code": "OOPS", "message": "x"}, "unknown error code"),
        ({"type": "rejection", "rejection": {"message": "x"}}, "untyped rejection"),
    ],
)
def test_each_event_shape_is_checked(event, why):
    with pytest.raises(ValidationError):
        STREAM_EVENT.validate_python({"query_id": stream()[0]["query_id"], "seq": 0, **event})


@pytest.mark.parametrize("code", ["LLM_UNAVAILABLE", "INDEX_UNAVAILABLE", "EVIDENCE_DELETED"])
def test_error_codes_come_from_the_answer_query_or_stream_contracts(code):
    event = {"type": "error", "code": code, "message": "x"}
    STREAM_EVENT.validate_python({"query_id": stream()[0]["query_id"], "seq": 0, **event})


def _with_gap():
    events = stream()
    del events[3]
    return events


def _two_finals():
    events = stream()
    events.insert(-1, {**events[-1], "seq": len(events) - 1})
    for seq, event in enumerate(events):
        event["seq"] = seq
    return events


def _card_ends_twice():
    events = stream()
    again = deepcopy(events[7])
    events.insert(8, again | {"state": "failed", "found": None})
    for seq, event in enumerate(events):
        event["seq"] = seq
    return events


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(_with_gap(), id="gap in seq"),
        pytest.param(changed(2, seq=1), id="repeated seq"),
        pytest.param(
            changed(4, query_id="99999999-9999-4999-8999-999999999999"), id="two questions"
        ),
        pytest.param(stream()[:-1], id="no final"),
        pytest.param(_two_finals(), id="two finals"),
        pytest.param(changed(9, version=1), id="text of a withdrawn version"),
        pytest.param(changed(4, version=3), id="reset skips a version"),
        pytest.param(changed(7, tool="search"), id="card changes its key"),
        pytest.param(_card_ends_twice(), id="card ends twice"),
        pytest.param([], id="empty"),
    ],
)
def test_whole_stream_rules(events):
    with pytest.raises(ValueError):
        validate_stream(events)


def test_agent_steps_and_tools_are_in_the_contract():
    assert {step.value for step in AgentStep} <= {step.value for step in Step}
    assert all(hasattr(Toolkit, f"_{name}") for name in TOOL_KEYS)  # keys name real R09 tools
