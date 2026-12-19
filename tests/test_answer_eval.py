"""R17 answer evaluation on invented SurvQA questions and runs. No real answer is scored here."""

import json
from itertools import count

from test_agent_tools import CALLER
from test_investigation import QUESTION, investigator

from recallcam_backend.query.evaluation import answer_eval
from recallcam_backend.query.evaluation.answer_eval import Run, RunRecorder, evaluate

VIDEO = "00000000-0000-0000-0000-0000000000aa"
OTHER_VIDEO = "00000000-0000-0000-0000-0000000000bb"
RECORDINGS = {VIDEO: {"camera_name": "Entrance"}, OTHER_VIDEO: {"camera_name": "Parking"}}


def item(id, type="Q1", answerable=True, language="en", value=None, start="10:00:00"):
    span = {
        "camera": "Entrance",
        "start": f"2026-12-12T{start}+01:00",
        "end": f"2026-12-12T{_plus(start)}+01:00",
    }
    evidence = [span] if answerable else []
    return {
        "id": id,
        "question": "q",
        "language": language,
        "type": type,
        "answerable": answerable,
        "value": value,
        "evidence": evidence,
    }


def _plus(start):  # 20 seconds later, for the labelled interval
    hours, minutes, seconds = (int(part) for part in start.split(":"))
    return f"{hours:02d}:{minutes:02d}:{seconds + 20:02d}"


def citation(video=VIDEO, start="10:00:00", end="10:00:20"):
    return {
        "id": "c1",
        "video_id": video,
        "t_start_abs": f"2026-12-12T{start}+01:00",
        "t_end_abs": f"2026-12-12T{end}+01:00",
    }


def answer(id, status="ANSWERED", citations=(), count=None, language="en", latency=3.0):
    body = {
        "status": status,
        "text": "…",
        "citations": list(citations),
        "other_evidence": [],
        "count": count,
        "plan": {"language": language},
    }
    outcome = {"type": "answer", "answer": body, "recordings": RECORDINGS}
    return Run(id=id, outcome=outcome, latency_s=latency, first_text_s=latency / 3)


def test_each_rule_of_the_specification_is_scored():
    items = [
        item("count", "Q2", value=2),
        item("wrong-count", "Q2", value=3),
        item("free"),
        item("unjudged", language="ar"),
        item("none", answerable=False),
        item("missed"),
        item("refused"),
    ]
    runs = {
        "count": answer("count", citations=[citation()], count=2),
        "wrong-count": answer("wrong-count", citations=[citation()], count=1),
        "free": answer("free", citations=[citation(), citation(OTHER_VIDEO)]),
        "unjudged": answer("unjudged", citations=[citation()], language="ar"),
        "none": answer("none", status="NOT_FOUND"),
        "missed": answer("missed", status="NOT_FOUND"),
        "refused": Run(id="refused", outcome={"type": "rejection", "rejection": {}}),
    }
    report = evaluate(items, runs, {"free": True})
    metrics = report["metrics"]
    # Judged: count, wrong-count, free, none, missed, refused. Right: count, free, none.
    assert metrics["judged"] == 6 and metrics["accuracy"] == 50.0
    assert report["unjudged"] == ["unjudged"]
    # Five citations on answerable questions; the Parking clip is on the wrong camera.
    assert metrics["citation_precision"] == 80.0
    assert metrics["unsupported_answers"] == 25.0  # "free" cites a clip with no evidence
    assert metrics["correct_not_found"] == 100.0
    assert metrics["false_not_found"] == round(100 / 6, 1)
    assert metrics["rejected"] == 1 and metrics["language_match"] == 100.0
    assert report["by_language"]["ar"] == {"questions": 1, "accuracy": None}
    assert report["targets"]["correct_not_found"] == "target"
    assert report["targets"]["accuracy"] == "below minimum"


def test_a_short_clip_inside_a_long_event_is_supported_but_not_precise():
    items = [item("long")]
    run = answer("long", citations=[citation(start="10:00:00", end="10:00:05")])
    metrics = evaluate(items, {"long": run})["metrics"]
    assert metrics["citation_precision"] == 0.0  # IoU 0.25
    assert metrics["citation_overlap"] == 100.0 and metrics["unsupported_answers"] == 0.0


def test_an_answer_to_an_unanswerable_question_is_unsupported():
    items = [item("none", answerable=False)]
    metrics = evaluate(items, {"none": answer("none", citations=[citation()])})["metrics"]
    assert metrics["accuracy"] == 0.0 and metrics["unsupported_answers"] == 100.0


def test_missing_and_stopped_runs_count_as_interrupted():
    items = [item("lost"), item("stopped")]
    runs = {"stopped": Run(id="stopped", outcome={"type": "cancelled", "message": "x"})}
    metrics = evaluate(items, runs)["metrics"]
    assert metrics["interrupted"] == 2 and metrics["accuracy"] == 0.0


def test_latency_and_streaming_measures():
    items = [item(str(n)) for n in range(4)]
    runs = {str(n): answer(str(n), latency=float(n + 1)) for n in range(4)}
    runs["0"].resets = 1
    metrics = evaluate(items, runs)["metrics"]
    assert metrics["median_latency_s"] == 2.5 and metrics["p90_latency_s"] == 4.0
    assert metrics["median_first_text_s"] == round(2.5 / 3, 2)
    assert metrics["answers_with_reset"] == 25.0


def test_recorder_measures_what_the_user_sees():
    ticks = count()
    recorder = RunRecorder("q", clock=lambda: float(next(ticks)))  # starts at 0
    recorder.event("tool", {"call_id": "a"})
    recorder.event("tool", {"call_id": "a"})  # same card, new state
    recorder.event("text", {"delta": "secret text"})
    recorder.event("reset", {"version": 2})
    run = recorder.finish({"type": "answer"})
    assert (run.first_text_s, run.resets, run.tool_calls, run.latency_s) == (1.0, 1, 1, 2.0)
    assert "secret" not in json.dumps(run.__dict__)


def test_runs_are_collected_through_the_streamed_chat():
    items = [{**item("live"), "question": QUESTION}]
    runs = answer_eval.collect(investigator(), items, CALLER)
    run = runs[0]
    assert run.outcome["type"] == "answer" and run.first_text_s is not None
    assert run.first_text_s <= run.latency_s
    report = evaluate(items, {r.id: r for r in runs})
    assert report["metrics"]["interrupted"] == 0


def test_command_line_reads_files(tmp_path, capsys):
    items = tmp_path / "items.jsonl"
    items.write_text(json.dumps(item("count", "Q2", value=2)) + "\n", encoding="utf-8")
    runs = tmp_path / "runs.jsonl"
    answer_eval.write_runs(runs, [answer("count", citations=[citation()], count=2)])
    judgements = tmp_path / "judgements.csv"
    judgements.write_text("\ufeffid,correct\ncount,no\n", encoding="utf-8")
    assert answer_eval.load_judgements(judgements) == {"count": False}
    assert answer_eval.main(["--items", str(items), "--runs", str(runs)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["metrics"]["accuracy"] == 100.0 and "details" not in report
