"""R16 planner evaluation: field accuracy of R02 plans against annotated cases.

A case gives a question and either the expected plan fields or the expected
rejection code. A follow-up case also gives `previous`, the question asked just
before: it is planned first and passed as `previous_plan`, as the chat does.
The planner runs with a fixed clock and camera list so time expressions and
camera choices are reproducible.

Scored fields: question_type, aggregation, cameras, time_range, subjects and
event_types for answerable cases; the rejection code for refusals. Field accuracy
is the share of correct fields over all scored fields; plan accuracy is the share
of cases with every field correct. Specification target: field accuracy >= 90 %
on 150 questions (R02).
"""

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from recallcam_backend.query.planner import CameraInfo, PlanningContext, QueryPlanner
from recallcam_shared.contracts.query import QueryPlan, QueryRejection

FIELDS = ("question_type", "aggregation", "cameras", "time_range", "subjects", "event_types")


@dataclass(frozen=True)
class PlannerCase:
    case_id: str
    question: str
    expected: dict | None  # None when a rejection is expected
    reject: str | None = None
    previous: str | None = None  # follow-up: the question asked just before


@dataclass(frozen=True)
class EvaluationSetup:
    """Fixed clock and named cameras used to write and score the cases."""

    now: datetime
    timezone: str
    cameras: dict[str, UUID]

    def context(self) -> PlanningContext:
        return PlanningContext(
            now=self.now,
            default_timezone=self.timezone,
            cameras={cid: CameraInfo(name, self.timezone) for name, cid in self.cameras.items()},
        )


@dataclass
class CaseResult:
    case_id: str
    fields: dict[str, bool] = field(default_factory=dict)
    error: str | None = None
    actual: dict | None = None  # what the planner returned, for reading failures

    @property
    def exact(self) -> bool:
        return self.error is None and all(self.fields.values())


def load_cases(path: Path) -> tuple[EvaluationSetup, list[PlannerCase]]:
    """JSON Lines: a first `setup` line, then one case per line."""
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    head, rows = lines[0]["setup"], lines[1:]
    setup = EvaluationSetup(
        now=datetime.fromisoformat(head["now"]).replace(tzinfo=ZoneInfo(head["timezone"])),
        timezone=head["timezone"],
        cameras={name: UUID(value) for name, value in head["cameras"].items()},
    )
    cases = [
        PlannerCase(
            row["id"], row["question"], row.get("expected"), row.get("reject"), row.get("previous")
        )
        for row in rows
    ]
    ids = Counter(case.case_id for case in cases)
    duplicates = [case_id for case_id, count in ids.items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate case ids: {duplicates}")
    return setup, cases


def _subjects(items: Iterable[dict]) -> list:
    def key(item: dict) -> tuple:
        carried = sorted((c["class"], c.get("colour")) for c in item.get("carried", []))
        colours = tuple(item.get(k) for k in ("upper_colour", "lower_colour", "colour"))
        return (item["class"], *map(str, colours), tuple(carried))

    return sorted(key(item) for item in items)


def _local(value: datetime, zone: str) -> str:
    return value.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%dT%H:%M")


def score_plan(
    plan: QueryPlan | QueryRejection, case: PlannerCase, setup: EvaluationSetup
) -> CaseResult:
    result = CaseResult(case.case_id, actual=_actual(plan, setup))
    if case.reject is not None:
        code = plan.code.value if isinstance(plan, QueryRejection) else None
        result.fields["rejection"] = code == case.reject
        return result
    if isinstance(plan, QueryRejection):
        result.error = f"unexpected rejection {plan.code.value}"
        result.fields = {name: False for name in FIELDS}
        return result

    expected = case.expected or {}
    actual = result.actual
    result.fields = {
        "question_type": actual["question_type"] == expected["question_type"],
        "aggregation": actual["aggregation"] == expected.get("aggregation", "none"),
        "cameras": actual["cameras"] == sorted(expected.get("cameras", [])),
        "time_range": actual["time"] == expected.get("time"),
        "subjects": _subjects(actual["subjects"]) == _subjects(expected.get("subjects", [])),
        "event_types": actual["event_types"] == sorted(expected.get("event_types", [])),
    }
    return result


def _actual(plan: QueryPlan | QueryRejection, setup: EvaluationSetup) -> dict:
    """The planner output in the case-file vocabulary (camera names, local times)."""
    if isinstance(plan, QueryRejection):
        return {"rejection": plan.code.value, "message": plan.message}
    names = {cid: name for name, cid in setup.cameras.items()}
    window = plan.time_range
    return {
        "question_type": plan.question_type.value,
        "aggregation": plan.aggregation.value,
        "cameras": sorted(names.get(c, str(c)) for c in plan.camera_ids),
        "time_expression": window.expression if window else None,
        "time": (
            {
                "start": _local(window.t_start_abs, setup.timezone),
                "end": _local(window.t_end_abs, setup.timezone),
            }
            if window
            else None
        ),
        "subjects": [s.model_dump(by_alias=True, exclude_none=True) for s in plan.subjects],
        "event_types": sorted(e.value for e in plan.event_types),
    }


def evaluate_planner(
    planner: QueryPlanner, cases: list[PlannerCase], setup: EvaluationSetup
) -> tuple[dict[str, float], list[CaseResult]]:
    results = []
    context = setup.context()
    for case in cases:
        try:
            asked = context
            if case.previous is not None:
                first = planner.plan(case.previous, context)
                if not isinstance(first, QueryPlan):
                    raise ValueError(f"previous question not planned: {first.code.value}")
                asked = replace(context, previous_plan=first)
            plan = planner.plan(case.question, asked)
        except Exception as error:  # an LLM or transport failure counts as a wrong plan
            failed = CaseResult(case.case_id, error=f"{type(error).__name__}: {error}")
            failed.fields = (
                {"rejection": False} if case.reject else {name: False for name in FIELDS}
            )
            results.append(failed)
            continue
        results.append(score_plan(plan, case, setup))
    return summarize(results), results


def summarize(results: list[CaseResult]) -> dict[str, float]:
    if not results:
        raise ValueError("No planner cases.")
    totals: Counter = Counter()
    correct: Counter = Counter()
    for result in results:
        for name, ok in result.fields.items():
            totals[name] += 1
            correct[name] += ok
    scored = sum(totals.values())
    report = {
        "cases": float(len(results)),
        "field_accuracy": 100.0 * sum(correct.values()) / scored,
        "plan_accuracy": 100.0 * sum(r.exact for r in results) / len(results),
        "errors": float(sum(r.error is not None for r in results)),
    }
    for name in totals:
        report[f"{name}_accuracy"] = 100.0 * correct[name] / totals[name]
    return report
