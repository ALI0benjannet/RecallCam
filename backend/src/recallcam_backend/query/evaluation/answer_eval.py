"""R17 answer evaluation: accuracy, citations, faithfulness, abstention, languages and latency.

Inputs are the verified SurvQA questions exported by R15 (`survqa export`) and one run of
the system per question: the final checked outcome, as streamed by the chat and stored by
R13, plus timings. Streamed text is never scored; only the final outcome is.

Rules (specification section 11, metric M6):

- **Unanswerable** question: right when the system says NOT_FOUND.
- **Q2 count**: right when `Answer.count` equals the label.
- **Other types**, including Q6 yes/no (SurvQA labels a "no" with the moment that proves
  it, so it is answerable): free text needs a judgement (a person, or an LLM checked by a
  person). Without one, the question is reported as unjudged and left out of the accuracy.
  NOT_FOUND on an answerable question is always wrong.
- A **citation is right** when it is on the labelled camera and its interval has IoU >= 0.5
  with a labelled interval (M6 Evidence). A **supported** citation only needs to overlap.
- An answer is **unsupported** (M6 Faithfulness) when it answers an unanswerable question
  or cites a clip that overlaps no labelled evidence. This is an automatic lower bound: a
  wrong sentence about the right clip still needs a judgement.
"""

import csv
import json
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from recallcam_shared.contracts.answer import AnswerStatus

IOU_THRESHOLD = 0.5
# (metric, comparison, minimum, target) from the specification, section 11.
TARGETS: dict[str, tuple[str, float, float]] = {
    "accuracy": (">=", 60.0, 75.0),
    "citation_precision": (">=", 85.0, 90.0),
    "unsupported_answers": ("<=", 5.0, 2.0),
    "correct_not_found": (">=", 80.0, 90.0),
    "median_latency_s": ("<=", 8.0, 5.0),
}
ANSWERED = {AnswerStatus.ANSWERED, AnswerStatus.EVIDENCE_ONLY}


@dataclass(frozen=True)
class Span:
    camera: str | None  # None: the camera is unknown
    start: datetime
    end: datetime


@dataclass
class Run:
    """One question asked to the system, read from the stream (or the R13 history)."""

    id: str
    outcome: dict  # the final line: answer, rejection, error or cancelled
    latency_s: float | None = None
    first_text_s: float | None = None  # time to the first checked sentence
    resets: int = 0
    tool_calls: int = 0


@dataclass
class Scored:
    id: str
    language: str
    type: str
    answerable: bool
    status: str  # the answer status, or the outcome type
    correct: bool | None  # None: needs a judgement
    citations: int = 0
    precise: int = 0  # IoU >= 0.5 with the labels
    supported: int = 0  # overlaps the labels
    unsupported: bool = False
    language_ok: bool | None = None
    notes: list[str] = field(default_factory=list)


def load_items(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def load_runs(path: Path) -> dict[str, Run]:
    runs = {}
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                run = Run(**json.loads(line))
                runs[run.id] = run
    return runs


def load_judgements(path: Path) -> dict[str, bool]:
    """CSV with `id` and `correct` (yes/no), written by the people who checked the answers."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        return {
            row["id"].strip(): row["correct"].strip().lower() in {"yes", "oui", "1", "true"}
            for row in csv.DictReader(file)
            if row.get("id", "").strip() and row.get("correct", "").strip()
        }


def iou(a: Span, b: Span) -> float:
    overlap = (min(a.end, b.end) - max(a.start, b.start)).total_seconds()
    if overlap <= 0:
        return 0.0
    union = (max(a.end, b.end) - min(a.start, b.start)).total_seconds()
    return overlap / union


def same_camera(a: Span, b: Span) -> bool:
    return a.camera is None or b.camera is None or a.camera == b.camera


def score(item: dict, run: Run | None, judgement: bool | None = None) -> Scored:
    answerable = bool(item["answerable"])
    base = dict(id=item["id"], language=item["language"], type=item["type"], answerable=answerable)
    if run is None:
        return Scored(**base, status="missing", correct=False, notes=["no run"])
    outcome = run.outcome
    if outcome.get("type") != "answer":
        # A refusal, an error or a stopped question gives no answer: wrong either way.
        return Scored(**base, status=outcome.get("type", "unknown"), correct=False)
    answer = outcome["answer"]
    status = AnswerStatus(answer["status"])
    labels = [
        Span(e.get("camera"), datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"]))
        for e in item.get("evidence", [])
    ]
    cited = [_span(c, outcome.get("recordings", {})) for c in answer.get("citations", [])]
    result = Scored(**base, status=status.value, correct=None, citations=len(cited))
    for clip in cited:
        overlaps = [iou(clip, label) for label in labels if same_camera(clip, label)]
        result.precise += any(value >= IOU_THRESHOLD for value in overlaps)
        result.supported += any(value > 0 for value in overlaps)
        if clip.camera is None:
            result.notes.append("camera of a cited clip unknown: compared on time only")
    answered = status in ANSWERED
    result.unsupported = answered and (not answerable or result.supported < len(cited))
    plan_language = (answer.get("plan") or {}).get("language")
    result.language_ok = plan_language == item["language"] if plan_language else None
    result.correct = _correct(item, answer, status, judgement)
    return result


def _correct(item: dict, answer: dict, status: AnswerStatus, judgement: bool | None):
    if not item["answerable"]:
        return status == AnswerStatus.NOT_FOUND
    if status == AnswerStatus.NOT_FOUND:
        return False
    if item["type"] == "Q2":
        return answer.get("count") == item["value"]
    return judgement  # free text: a person decides


def _span(citation: dict, recordings: dict) -> Span:
    recording = recordings.get(str(citation["video_id"])) or {}
    return Span(
        recording.get("camera_name"),
        datetime.fromisoformat(citation["t_start_abs"]),
        datetime.fromisoformat(citation["t_end_abs"]),
    )


def evaluate(
    items: list[dict], runs: dict[str, Run], judgements: dict[str, bool] | None = None
) -> dict[str, Any]:
    if not items:
        raise ValueError("No SurvQA questions.")
    judgements = judgements or {}
    scored = [score(i, runs.get(i["id"]), judgements.get(i["id"])) for i in items]
    report: dict[str, Any] = {"questions": len(items), "metrics": _metrics(scored, runs)}
    report["by_language"] = _grouped(scored, lambda s: s.language)
    report["by_type"] = _grouped(scored, lambda s: s.type)
    report["targets"] = _targets(report["metrics"])
    report["unjudged"] = [s.id for s in scored if s.correct is None]
    report["details"] = [asdict(s) for s in scored]
    return report


def _metrics(scored: list[Scored], runs: dict[str, Run]) -> dict[str, float | int | None]:
    judged = [s for s in scored if s.correct is not None]
    answerable = [s for s in scored if s.answerable]
    unanswerable = [s for s in scored if not s.answerable]
    answered = [s for s in scored if s.status in {a.value for a in ANSWERED}]
    cited = sum(s.citations for s in answerable)
    measured = [runs[s.id] for s in scored if s.id in runs]
    latencies = [r.latency_s for r in measured if r.latency_s is not None]
    first_text = [r.first_text_s for r in measured if r.first_text_s is not None]
    return {
        "accuracy": _percent(sum(bool(s.correct) for s in judged), len(judged)),
        "judged": len(judged),
        "citation_precision": _percent(sum(s.precise for s in answerable), cited),
        "citation_overlap": _percent(sum(s.supported for s in answerable), cited),
        "unsupported_answers": _percent(sum(s.unsupported for s in answered), len(answered)),
        "correct_not_found": _percent(
            sum(s.status == AnswerStatus.NOT_FOUND for s in unanswerable), len(unanswerable)
        ),
        "false_not_found": _percent(
            sum(s.status == AnswerStatus.NOT_FOUND for s in answerable), len(answerable)
        ),
        "language_match": _percent(
            sum(bool(s.language_ok) for s in scored if s.language_ok is not None),
            sum(s.language_ok is not None for s in scored),
        ),
        "unanswerable_share": _percent(len(unanswerable), len(scored)),
        "median_latency_s": _round(statistics.median(latencies)) if latencies else None,
        "p90_latency_s": _round(_quantile(latencies, 0.9)) if latencies else None,
        "median_first_text_s": _round(statistics.median(first_text)) if first_text else None,
        "answers_with_reset": _percent(sum(r.resets > 0 for r in measured), len(measured)),
        "interrupted": sum(s.status in {"cancelled", "error", "missing"} for s in scored),
        "rejected": sum(s.status == "rejection" for s in scored),
    }


def _grouped(scored: list[Scored], key: Callable[[Scored], str]) -> dict[str, dict]:
    groups: dict[str, list[Scored]] = defaultdict(list)
    for item in scored:
        groups[key(item)].append(item)
    return {
        name: {
            "questions": len(items),
            "accuracy": _percent(
                sum(bool(s.correct) for s in items if s.correct is not None),
                sum(s.correct is not None for s in items),
            ),
        }
        for name, items in sorted(groups.items())
    }


def _targets(metrics: dict) -> dict[str, str]:
    """`target`, `minimum`, `below minimum`, or `not measured` for each M6 metric."""
    result = {}
    for name, (direction, minimum, target) in TARGETS.items():
        value = metrics.get(name)
        if value is None:
            result[name] = "not measured"
            continue
        better = (lambda a, b: a >= b) if direction == ">=" else (lambda a, b: a <= b)
        result[name] = (
            "target"
            if better(value, target)
            else "minimum" if better(value, minimum) else "below minimum"
        )
    return result


def _percent(part: int, whole: int) -> float | None:
    return round(100.0 * part / whole, 1) if whole else None


def _round(value: float) -> float:
    return round(value, 2)


def _quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


# --- Collecting runs ---------------------------------------------------------------------


class RunRecorder:
    """Receives the chat's stream events and measures what the user sees.

    Pass `recorder.event` as the agent's event sink; `recorder.finish(outcome)` gives the
    run. Only timings and counts are kept, never the streamed text.
    """

    def __init__(self, question_id: str, clock: Callable[[], float] = perf_counter) -> None:
        self.question_id = question_id
        self.clock = clock
        self.started = clock()
        self.first_text: float | None = None
        self.resets = 0
        self.tools: set[str] = set()

    def event(self, kind: str, fields: dict) -> None:
        if kind == "text" and self.first_text is None:
            self.first_text = self.clock() - self.started
        elif kind == "reset":
            self.resets += 1
        elif kind == "tool":
            self.tools.add(fields["call_id"])

    def finish(self, outcome: dict) -> Run:
        return Run(
            id=self.question_id,
            outcome=outcome,
            latency_s=_round(self.clock() - self.started),
            first_text_s=None if self.first_text is None else _round(self.first_text),
            resets=self.resets,
            tool_calls=len(self.tools),
        )


def write_runs(path: Path, runs: Iterable[Run]) -> None:
    """Replace the file in one step, so a failed write keeps the previous runs."""
    draft = path.with_name(path.name + ".tmp")
    with draft.open("w", encoding="utf-8") as file:
        for run in runs:
            file.write(json.dumps(asdict(run), ensure_ascii=False, default=str) + "\n")
    draft.replace(path)


def collect(
    investigator: Any,
    items: list[dict],
    caller: Any,
    *,
    request_for: Callable[[dict], Any] | None = None,
    camera_names: Callable[[set[str]], dict[str, str]] = lambda video_ids: {},
    clock: Callable[[], float] = perf_counter,
) -> list[Run]:
    """Ask each SurvQA question to an `Investigator` (R12) and record what the chat shows.

    `request_for` builds the `InvestigationRequest` (for example the camera-day as period);
    `camera_names` maps video IDs to camera names, as the chat's `recordings` field does.
    The investigator's clock should be the question's `asked_at` for relative times.
    """
    from recallcam_backend.query.investigation import InvestigationRequest
    from recallcam_shared.contracts.answer import Answer

    def default(item: dict) -> InvestigationRequest:
        return InvestigationRequest(question=item["question"], purpose="SurvQA evaluation (R17)")

    runs = []
    for item in items:
        recorder = RunRecorder(item["id"], clock)
        try:
            result = investigator.run((request_for or default)(item), caller, events=recorder.event)
        except Exception as error:  # noqa: BLE001 - one failure must not stop the evaluation
            runs.append(recorder.finish({"type": "error", "message": type(error).__name__}))
            continue
        if isinstance(result, Answer):
            body = result.model_dump(mode="json")
            ids = {str(c["video_id"]) for c in body["citations"] + body["other_evidence"]}
            names = camera_names(ids)
            outcome = {
                "type": "answer",
                "answer": body,
                "recordings": {i: {"camera_name": names[i]} for i in ids if i in names},
            }
        else:
            outcome = {"type": "rejection", "rejection": result.model_dump(mode="json")}
        runs.append(recorder.finish(outcome))
    return runs


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m recallcam_backend.query.evaluation.answer_eval",
        description="Score system answers against exported SurvQA questions (R17).",
    )
    parser.add_argument("--items", type=Path, required=True, help="survqa export output")
    parser.add_argument("--runs", type=Path, required=True, help="one run per question (JSONL)")
    parser.add_argument("--judgements", type=Path, help="CSV: id, correct (yes/no)")
    parser.add_argument("--details", action="store_true", help="include every question")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    judgements = load_judgements(args.judgements) if args.judgements else {}
    report = evaluate(load_items(args.items), load_runs(args.runs), judgements)
    if not args.details:
        report.pop("details")
    json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
