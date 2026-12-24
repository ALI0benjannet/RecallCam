"""R17 `collect`: how a SurvQA question becomes a chat request. Everything is invented."""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from recallcam_backend.query.evaluation.answer_eval import Run, load_runs, write_runs
from recallcam_backend.query.evaluation.collect import (
    Setup,
    answered_runs,
    describe,
    parse_cameras,
    request_for,
    warm_up,
)
from recallcam_backend.query.tools.base import ToolError

ITEM = {
    "id": "ons-001",
    "question": "When did someone walk past the glass doors?",
    "cameras": ["citic-hallseg"],
    "period": {"start": "2021-10-06T22:00:00+02:00", "end": "2021-10-06T22:08:54+02:00"},
}


def test_cameras_pair_a_survqa_camera_with_an_app_camera_name():
    assert parse_cameras(["citic-hallseg=Hall doors", "citic-pc = Passage"]) == {
        "citic-hallseg": "Hall doors",
        "citic-pc": "Passage",
    }
    for wrong in ("citic-hallseg", "=Hall", "citic-hallseg="):
        with pytest.raises(Setup):
            parse_cameras([wrong])


def test_a_question_is_asked_on_its_cameras_over_its_camera_day():
    camera = uuid4()
    request = request_for(ITEM, {"citic-hallseg": camera}, "SurvQA evaluation (R17)")
    assert request.camera_ids == [camera]
    assert request.t_start_abs == datetime.fromisoformat("2021-10-06T22:00:00+02:00")
    # The recording lasts a fraction of a second more than the manifest says.
    assert request.t_end_abs == datetime.fromisoformat("2021-10-06T22:08:55+02:00")
    assert request.question == ITEM["question"]


def test_a_cross_camera_question_needs_every_camera():
    item = ITEM | {"cameras": ["citic-hallseg", "citic-pc", "citic-hallseg"]}
    ids = {"citic-hallseg": uuid4(), "citic-pc": uuid4()}
    assert request_for(item, ids, "purpose").camera_ids == list(ids.values())
    with pytest.raises(Setup, match="citic-pc"):
        request_for(item, {"citic-hallseg": uuid4()}, "purpose")


class Encoder:
    def __init__(self, failures=0):
        self.failures, self.calls = failures, 0

    def encode(self, texts):
        self.calls += 1
        if self.calls <= self.failures:
            raise ToolError("The query embedding service is unavailable or incompatible.")
        return [[1.0]]


def dense(**encoders):
    names = ("visual", "caption", "summary")
    ready = {name: SimpleNamespace(encoder=encoders.get(name, Encoder())) for name in names}
    return SimpleNamespace(**ready)


def test_questions_wait_for_the_query_encoders():
    """Loading encoders make the search skip its dense retrievers without saying so."""
    waits = []
    caption = Encoder(failures=2)
    warm_up(dense(caption=caption), 60, clock=lambda: sum(waits), pause=waits.append)
    assert caption.calls == 3 and waits == [5, 5]


def test_nothing_is_measured_without_dense_search():
    waits = []
    with pytest.raises(Setup, match="visual query encoder is not ready"):
        warm_up(
            dense(visual=Encoder(failures=99)), 12, clock=lambda: sum(waits), pause=waits.append
        )
    assert waits == [5, 5, 5]
    search = dense()
    search.summary = None
    with pytest.raises(Setup, match="not configured: summary"):
        warm_up(search, 12)


def test_a_resumed_collection_keeps_the_answers_and_asks_failures_again(tmp_path):
    path = tmp_path / "runs.jsonl"
    assert answered_runs(path) == []
    answered = Run("ons-001", {"type": "answer", "answer": {"status": "NOT_FOUND"}}, 12.3)
    refused = Run("ons-002", {"type": "rejection", "rejection": {}}, 1.0)
    failed = Run("ons-003", {"type": "error", "message": "OSError"}, 2.0)
    write_runs(path, [answered, refused, failed])
    assert answered_runs(path) == [answered, refused]


def test_a_failed_write_keeps_the_runs_already_saved(tmp_path):
    path = tmp_path / "runs.jsonl"
    saved = Run("ons-001", {"type": "answer"}, 12.3)
    write_runs(path, [saved])

    def interrupted():
        yield saved
        raise OSError("Cannot allocate memory")

    with pytest.raises(OSError):
        write_runs(path, interrupted())
    assert load_runs(path) == {"ons-001": saved}


def test_progress_says_why_there_is_no_answer():
    late = {"status": "EVIDENCE_ONLY", "failure": "DEADLINE_EXCEEDED"}
    assert (
        describe(Run("ons-001", {"type": "answer", "answer": late}, 104.78))
        == "EVIDENCE_ONLY (DEADLINE_EXCEEDED) in 104.8 s"
    )
    assert (
        describe(Run("ons-001", {"type": "answer", "answer": {"status": "ANSWERED"}}, 9))
        == "ANSWERED in 9.0 s"
    )
    assert describe(Run("ons-001", {"type": "error", "message": "OSError"})) == (
        "error (OSError) in 0.0 s"
    )
