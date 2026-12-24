"""R15 SurvQA files, reviews, split and freeze. Every question and time here is invented."""

import json
from datetime import date, timedelta

import pytest

from recallcam_backend.query.evaluation.survqa import benchmark
from recallcam_backend.query.evaluation.survqa.__main__ import ROOT, main
from recallcam_backend.query.evaluation.survqa.comparison import State, agreement, state, verified
from recallcam_backend.query.evaluation.survqa.records import (
    QUESTION_COLUMNS,
    RESOLUTION_COLUMNS,
    REVIEW_COLUMNS,
    CameraDay,
    load,
    read_rows,
    write_rows,
)
from recallcam_shared.camera_days.models import CameraDaySpec, FootageManifest, FootageSource
from recallcam_shared.camera_days.timeline import plan_camera_day, survqa_entry

GOOD = {
    "id": "ons-001",
    "camera_days": "hall-1",
    "language": "en",
    "type": "Q1",
    "difficulty": "single_hop",
    "question": "When did a person with a red backpack enter?",
    "answerable": "yes",
    "answer": "At 10:00:20.",
    "evidence": "hall-1 10:00:20-10:00:30",
    "origin": "manual",
}
NOTHING = {"answerable": "no", "answer": "", "evidence": ""}


def day(name, source, split=None, **changes):
    return {
        "id": name,
        "camera": name.split("-")[0],
        "dataset": "made-up",
        "timezone": "Africa/Tunis",
        "start": "2026-03-02T09:00:00",
        "end": "2026-03-02T13:00:00",
        "simulated_timeline": True,
        "sources": [source],
        "split": split,
    } | changes


@pytest.fixture
def files(tmp_path):
    """Write the given rows and read the benchmark again."""
    days = [day("hall-1", "a", "validation"), day("hall-2", "b", "test")]
    days.append(day("parking-1", "c", "validation"))
    dataset = {"id": "made-up", "name": "Made up", "source": "none", "licence": None}
    dataset |= {"terms": "none", "checked_on": "2026-12-17", "approved_by": "ons"}

    def write(questions=(), reviews=(), resolutions=(), camera_days=days):
        manifest = {"version": "t", "annotators": ["ali", "ons"], "datasets": [dataset]}
        manifest["camera_days"] = camera_days
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        for folder, columns, rows, owner in (
            ("questions", QUESTION_COLUMNS, questions, lambda r: r["id"].rsplit("-", 1)[0]),
            ("reviews", REVIEW_COLUMNS, reviews, lambda r: r["by"]),
        ):
            (tmp_path / folder).mkdir(exist_ok=True)
            for name in ("ali", "ons"):
                mine = [{c: r.get(c, "") for c in columns} for r in rows if owner(r) == name]
                write_rows(tmp_path / folder / f"{name}.csv", columns, mine)
        write_rows(tmp_path / "resolutions.csv", RESOLUTION_COLUMNS, list(resolutions))
        return load(tmp_path)

    write.root = tmp_path
    return write


def review(question=GOOD, by="ali", **label):
    return question | {"by": by} | label


def problem(files, **changes):
    data = files([GOOD | changes])
    assert len(data.problems) == 1 and not data.questions, data.problems
    return data.problems[0]


# --- files -------------------------------------------------------------------


def test_committed_files_are_valid():
    """The real benchmark folder must always load. It may still be empty."""
    assert load(ROOT).problems == []


def test_question_is_read_with_its_times(files):
    data = files([GOOD])
    assert data.problems == []
    span = data.questions["ons-001"].label.evidence[0]
    assert data.days["hall-1"].absolute(span.start).isoformat() == "2026-03-02T10:00:20+01:00"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"id": "ons-1"}, "ons-001"),
        ({"camera_days": "roof-1"}, "camera-days"),
        ({"camera_days": "hall-1 hall-2"}, "different splits"),
        ({"type": "Q9"}, "type must be one of"),
        ({"language": "ar"}, "given language"),
        ({"question": "Find the muslim man"}, "sensitive filter"),
        ({"evidence": ""}, "needs evidence"),
        ({"evidence": "hall-1 10:00"}, "must look like"),
        ({"evidence": "parking-1 10:00:20-10:00:30"}, "not in camera_days"),
        ({"evidence": "hall-1 10:00:30-10:00:20"}, "ends before"),
        ({"evidence": "hall-1 12:59:00-13:00:01"}, "outside the camera-day"),
        ({"answerable": "no"}, "unanswerable question has no"),
        ({"type": "Q2", "value": "0"}, "count of zero is unanswerable"),
        ({"type": "Q6", "value": "maybe"}, "value must be one of"),
        ({"value": "3"}, "only for Q2"),
        ({"type": "Q3"}, "key facts"),
        ({"type": "Q5"}, "two cameras"),
        ({"asked_at": "2026-03-02T10:00:00+01:00"}, "without an offset"),
    ],
)
def test_mistakes_are_explained_with_their_line(files, changes, expected):
    message = problem(files, **changes)
    assert message.startswith("questions/ons.csv:2") and expected in message


def test_duplicates_and_translations_are_checked(files):
    french = GOOD | {"id": "ons-002", "language": "fr", "translation_of": "ons-001"}
    french["question"] = "Quand une personne avec un sac à dos rouge est-elle entrée ?"
    assert files([GOOD, french]).problems == []
    assert "type" in files([GOOD, french | {"type": "Q4"}]).problems[0]
    assert "original" in files([french]).problems[0]
    again = GOOD | {"id": "ons-002", "question": "when did a person with a red backpack enter"}
    assert "already exists" in files([GOOD, again]).problems[0]


def test_night_times_belong_to_the_next_date(files):
    night = day("hall-1", "a", start="2026-03-02T20:00:00", end="2026-03-03T04:00:00")
    data = files([GOOD | {"evidence": "hall-1 23:59:50-00:00:10"}], camera_days=[night])
    span = data.questions["ons-001"].label.evidence[0]
    assert (span.end - span.start).total_seconds() == 20 and span.end.day == 3


def test_file_saved_by_a_french_spreadsheet(files):
    files()
    path = files.root / "questions" / "ons.csv"
    arabic = GOOD | {"language": "ar", "question": "متى دخل شخص يحمل حقيبة حمراء؟"}
    lines = [QUESTION_COLUMNS, [f'"{arabic.get(c, "")}"' for c in QUESTION_COLUMNS]]
    path.write_text("\r\n".join(";".join(x) for x in lines), encoding="utf-8-sig")
    data = load(files.root)
    assert data.problems == []
    assert data.questions["ons-001"].question == arabic["question"]


# --- reviews -----------------------------------------------------------------


def test_assign_hides_the_answer_and_keeps_finished_reviews(files):
    data = files([GOOD, GOOD | {"id": "ali-001", "question": "When did a car stop?"}])
    assert benchmark.assign(data) == {"ali": 1, "ons": 1}
    path = files.root / "reviews" / "ali.csv"
    [(_, row)] = read_rows(path, REVIEW_COLUMNS)
    assert row["question"] == GOOD["question"]
    assert not any(row[c] for c in ("answerable", "answer", "evidence"))
    row |= NOTHING
    write_rows(path, REVIEW_COLUMNS, [row])
    assert benchmark.assign(load(files.root)) == {}
    assert load(files.root).reviews["ons-001"].label.answerable is False


def test_review_rules(files):
    own = review(by="ons")
    assert "own question" in files([GOOD], [own]).problems[0]
    stale = review(question=GOOD | {"question": "Old wording"})
    assert "changed after" in files([GOOD], [stale]).problems[0]


def check(files, question, label, *resolutions):
    data = files([question], [review(question, **label)], resolutions)
    assert data.problems == []
    return state(data, data.questions["ons-001"]), data


def test_two_matching_labels_verify_a_question(files):
    close = {"evidence": "hall-1 10:00:21-10:00:31"}  # IoU 9/11
    assert check(files, GOOD, close)[0] == State.VERIFIED
    assert check(files, GOOD, {"evidence": "hall-1 10:00:26-10:00:36"})[0] == State.TO_RESOLVE
    extra = {"evidence": "hall-1 10:00:20-10:00:30; hall-1 11:00:00-11:00:05"}
    assert check(files, GOOD, extra)[0] == State.TO_RESOLVE
    assert check(files, GOOD, NOTHING)[0] == State.TO_RESOLVE
    count = GOOD | {"type": "Q2", "value": "2"}
    assert check(files, count, {"value": "3"})[0] == State.TO_RESOLVE
    assert check(files, count, {})[0] == State.VERIFIED
    empty = GOOD | NOTHING
    assert check(files, empty, {})[0] == State.VERIFIED


def resolution(decision, **changes):
    row = dict.fromkeys(RESOLUTION_COLUMNS, "")
    return row | {"id": "ons-001", "decision": decision, "decided_by": "ons ali"} | changes


def test_resolution_chooses_the_label_but_agreement_stays(files):
    other = {"evidence": "hall-1 11:00:00-11:00:10", "answer": "At 11:00:00."}
    found, data = check(files, GOOD, other, resolution("reviewer"))
    assert found == State.VERIFIED and verified(data)[0].label.answer == "At 11:00:00."
    assert agreement(data)["same_answer_percent"] == 0.0
    new = resolution("new", answerable="no")
    assert verified(check(files, GOOD, other, new)[1])[0].label.answerable is False
    assert check(files, GOOD, other, resolution("drop"))[0] == State.DROPPED
    alone = files([GOOD], [review(**other)], [resolution("author", decided_by="ons")])
    assert "must name" in alone.problems[0]


def test_summaries_need_a_human_judgement(files):
    summary = GOOD | {"type": "Q3", "facts": "two people enter | a van leaves"}
    found, data = check(files, summary, {})
    assert found == State.TO_RESOLVE and agreement(data)["answers_to_judge"] == 1
    assert check(files, summary, {}, resolution("author"))[0] == State.TO_RESOLVE
    judged = resolution("author", same_answer="yes")
    assert check(files, summary, {}, judged)[0] == State.VERIFIED


def test_agreement_numbers(files):
    second = GOOD | {"id": "ons-002", "question": "When did a car stop?"}
    third = GOOD | {"id": "ons-003", "question": "When did a dog run?"} | NOTHING
    fourth = GOOD | {"id": "ons-004", "question": "When did a bus stop?"}
    half = review(second, evidence="hall-1 10:00:20-10:00:30; hall-1 11:00:00-11:00:10")
    data = files(
        [GOOD, second, third, fourth], [review(), half, review(third), review(fourth, **NOTHING)]
    )
    report = agreement(data)
    assert report["double_labelled"] == 4 and report["same_answer_percent"] == 50.0
    assert report["intervals"] == 3 and report["iou_at_least_0.5_percent"] == 66.7
    assert report["answerable_kappa"] == 0.5


# --- split and freeze --------------------------------------------------------


def test_split_keeps_linked_days_together(files):
    days = [day("hall-1", "a"), day("hall-2", "a"), day("parking-1", "c"), day("gate-1", "d")]
    both = GOOD | {
        "id": "ons-002",
        "type": "Q5",
        "camera_days": "parking-1 gate-1",
        "question": "Where did the person in white go?",
        "evidence": "parking-1 10:00:00-10:00:05; gate-1 10:01:00-10:01:05",
    }
    data = files([GOOD, both], camera_days=days)
    assert data.problems == []
    proposal = benchmark.propose_split(data)
    assert proposal["hall-1"] == proposal["hall-2"] != proposal["parking-1"]
    assert proposal["parking-1"] == proposal["gate-1"]
    assert benchmark.propose_split(data) == proposal


def test_shared_source_across_splits_is_reported(files):
    days = [day("hall-1", "a", "validation"), day("hall-2", "a", "test")]
    assert benchmark.split_problems(files(camera_days=days)) == ["source a is in both splits"]


def test_frozen_test_split_cannot_change(files, capsys):
    test = GOOD | {"id": "ons-002", "camera_days": "hall-2"}
    test["evidence"] = "hall-2 10:00:20-10:00:30"
    root = ["--root", str(files.root)]
    with pytest.raises(benchmark.NotReady, match="ons-002"):
        benchmark.freeze(files([GOOD, test]))
    rows = [GOOD, test], [review(), review(test)]
    files(*rows)
    assert main(["export", "--split", "test", *root]) == 1
    lock = benchmark.freeze(load(files.root), date(2026, 12, 17))
    assert lock["questions"] == 1
    assert "398 more verified questions" in lock["not_met"]
    assert main(["check", *root]) == 0
    capsys.readouterr()
    assert main(["export", "--split", "test", *root]) == 0
    item = json.loads(capsys.readouterr().out)
    assert item["id"] == "ons-002" and item["asked_at"] == "2026-03-02T13:00:00+01:00"
    assert item["evidence"][0]["start"] == "2026-03-02T10:00:20+01:00"

    changed = test | {"answer": "Later."}
    files([GOOD, changed], [review(), review(test)])
    assert main(["check", *root]) == 1
    assert "changed after it was frozen" in capsys.readouterr().out
    assert main(["export", "--split", "test", *root]) == 1
    files([GOOD | {"answer": "New."}, test], rows[1])  # validation may still change
    assert main(["check", *root]) == 0


def test_development_days_stay_out_of_the_benchmark(files, capsys):
    """Development footage serves the pilot only: no split, no target, no test score."""
    days = [day("hall-1", "a"), day("parking-1", "c"), day("dev-1", "z", development=True)]
    pilot = GOOD | {"id": "ons-002", "camera_days": "dev-1"}
    pilot["evidence"] = "dev-1 10:00:20-10:00:30"
    data = files([GOOD, pilot], [review(), review(pilot)], camera_days=days)
    assert data.problems == []
    assert set(benchmark.propose_split(data)) == {"hall-1", "parking-1"}

    days = [day("hall-1", "a", "validation"), day("hall-2", "b", "test")]
    days.append(day("dev-1", "z", development=True))
    data = files([GOOD, pilot], [review(), review(pilot)], camera_days=days)
    assert benchmark.split_problems(data) == []
    assert [i["id"] for i in benchmark.export_items(data, "development")] == ["ons-002"]
    assert [i["id"] for i in benchmark.export_items(data, "validation")] == ["ons-001"]
    assert benchmark.export_items(data, "test") == []
    report = benchmark.progress(data)
    assert report["development"] == {"camera_days": 1, "questions": 1}
    assert report["by_split"] == {"validation": 1}
    assert "camera-days: 2" in report["missing"]  # the development day is not counted
    capsys.readouterr()
    assert main(["export", "--split", "development", "--root", str(files.root)]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "ons-002"


def test_development_days_cannot_leak_into_the_test_split(files):
    days = [day("hall-1", "a", "validation"), day("hall-2", "z", "test")]
    days.append(day("dev-1", "z", development=True))
    assert benchmark.split_problems(files(camera_days=days)) == [
        "source z is in a development camera-day and the test split"
    ]
    with pytest.raises(ValueError, match="development camera-day has no split"):
        CameraDay.model_validate(day("dev-1", "z", "validation", development=True))
    days = [day("hall-1", "a", "validation"), day("dev-1", "z", development=True)]
    mixed = GOOD | {"camera_days": "hall-1 dev-1"}
    assert "mix development days" in problem_with(files, mixed, days)


def problem_with(files, question, camera_days):
    data = files([question], camera_days=camera_days)
    assert len(data.problems) == 1 and not data.questions, data.problems
    return data.problems[0]


def test_status_lists_what_is_missing(files, capsys):
    files([GOOD])
    assert main(["status", "--root", str(files.root)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["states"]["unassigned"] == 1
    assert "400 more verified questions" in report["missing"]
    assert "less than 20 hours of footage" in report["missing"]


def test_a_p05_camera_day_is_accepted_as_written():
    """P05 writes survqa.json for each built camera-day; it must load without edits."""
    terms = {
        "dataset": "ucf-crime",
        "name": "UCF-Crime videos",
        "url": "https://example.invalid/ucf",
        "licence": "fixture",
        "terms": "fixture terms",
        "checked_on": "2026-12-18",
    }
    sources = [
        FootageSource(source_id=n, dataset="ucf-crime", path=f"clips/{n}.mp4") for n in ("A", "B")
    ]
    plan = plan_camera_day(
        CameraDaySpec(
            camera_day_id="entrance-01",
            camera="entrance",
            viewpoint="Fixed camera facing a shop entrance",
            dataset="ucf-crime",
            timezone="Africa/Tunis",
            start="2026-03-02T08:00:00",
            clips=[{"source_id": "A"}, {"source_id": "B"}],
            output={"frame_rate": 10},
        ),
        FootageManifest(datasets=[terms], sources=sources),
        {"A": 3600, "B": 7200},
    )
    camera_day = CameraDay.model_validate(json.loads(json.dumps(survqa_entry(plan))))
    assert (camera_day.id, camera_day.sources, camera_day.split) == (
        "entrance-01",
        ["A", "B"],
        None,
    )
    assert camera_day.end - camera_day.start == timedelta(hours=3)


def test_unreviewed_pilot_questions_export_for_development_only(files, capsys):
    """Trying the system on the pilot before review; never for validation or test."""
    days = [day("hall-1", "a", "validation"), day("dev-1", "z", development=True)]
    pilot = GOOD | {"id": "ons-002", "camera_days": "dev-1"}
    pilot["evidence"] = "dev-1 10:00:20-10:00:30"
    draft = pilot | {"id": "ons-003", "question": "When did someone leave?"}
    data = files([GOOD, pilot, draft], [review(pilot)], camera_days=days)
    assert [i["id"] for i in benchmark.export_items(data, "development")] == ["ons-002"]
    items = benchmark.export_items(data, "development", unreviewed=True)
    assert [(i["id"], i["reviewed"]) for i in items] == [("ons-002", True), ("ons-003", False)]
    assert items[1]["cameras"] == ["dev"]
    assert items[1]["period"] == {
        "start": "2026-03-02T09:00:00+01:00",
        "end": "2026-03-02T13:00:00+01:00",
    }
    with pytest.raises(benchmark.NotReady, match="development split"):
        benchmark.export_items(data, "validation", unreviewed=True)
    capsys.readouterr()
    root = ["--root", str(files.root)]
    assert main(["export", "--split", "development", "--unreviewed", *root]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2
    assert main(["export", "--split", "test", "--unreviewed", *root]) == 1
