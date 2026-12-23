"""R16 search diagnostic on the R03 synthetic corpus: no LLM, index or database."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_hybrid_retrieval import CAM, REV, VIDEO, build_search, plan

from recallcam_backend.query.authorization import Caller, Catalogue, RecordingState
from recallcam_backend.query.evaluation.__main__ import main
from recallcam_backend.query.evaluation.search_diagnostic import SearchDiagnostic
from recallcam_backend.query.planner import CameraInfo
from recallcam_backend.query.ranking import Ranker
from recallcam_shared.contracts.access import Role
from recallcam_shared.contracts.query import QueryErrorCode, QueryRejection

ADMIN = Caller(user_id=VIDEO, role=Role.ADMINISTRATOR)
CATALOGUE = Catalogue(
    camera_ids=frozenset({CAM}),
    recordings={VIDEO: RecordingState(VIDEO, CAM, "ready", REV)},
)


class FixedPlanner:
    def __init__(self, result):
        self.result, self.questions = result, []

    def plan(self, question, context):
        self.questions.append((question, context))
        return self.result


def diagnostic(planner, catalogue=CATALOGUE):
    search = build_search()
    return SearchDiagnostic(
        planner=planner,
        search=search,
        ranker=Ranker(search),
        cameras=lambda: {CAM: CameraInfo("Entrance", "Africa/Tunis")},
        catalogue=lambda: catalogue,
        default_timezone="Africa/Tunis",
    )


def test_reports_plan_scope_each_retriever_and_ranking():
    planner = FixedPlanner(plan())
    now = datetime(2026, 12, 17, 14, 30, tzinfo=ZoneInfo("Africa/Tunis"))
    report = diagnostic(planner).run("When did someone enter?", ADMIN, now)

    assert planner.questions[0][1].cameras == {CAM: CameraInfo("Entrance", "Africa/Tunis")}
    assert report["now"] == "2026-12-17 14:30:00"
    assert report["plan"]["question_type"] == "Q1" and report["plan"]["routed_to"]
    assert report["scope"]["cameras"] == ["Entrance"]
    assert report["scope"]["published_revisions"] == 1
    retrievers = report["retrievers"]
    assert retrievers["sql_events"]["hits"] >= 1
    assert retrievers["dense_visual"] == {"skipped": "not configured"}
    top = report["ranking"]["top"][0]
    assert top["rank"] == 1 and top["camera"] == "Entrance"
    assert {"sql_events", "bm25"} <= set(top["found_by"])
    assert report["ranking"]["dropped_by_visibility"] == 0
    structured = report["structured"]  # plan: person ENTRY in the synthetic corpus
    assert structured["events"] >= structured["distinct_tracks"] >= 1
    assert set(structured["by_event_type"]) <= {"ENTRY"}
    assert report["scope"]["areas"] == []  # the synthetic store has no configuration
    assert "tracks" not in structured  # track search needs the PostgreSQL store


def test_rejection_stops_before_search():
    rejection = QueryRejection(
        producer_version="test/1",
        question="Who is that man?",
        language="en",
        code=QueryErrorCode.SENSITIVE_ATTRIBUTE,
        message="Not allowed.",
    )
    report = diagnostic(FixedPlanner(rejection)).run("Who is that man?", ADMIN)
    assert report["rejection"]["code"] == "SENSITIVE_ATTRIBUTE"
    assert "retrievers" not in report and "ranking" not in report


def test_no_published_recording_is_reported_as_a_scope_error():
    empty = Catalogue(camera_ids=frozenset({CAM}), recordings={})
    report = diagnostic(FixedPlanner(plan()), empty).run("When did someone enter?", ADMIN)
    assert "error" in report["scope"] and "retrievers" not in report


def test_search_needs_a_question(capsys):
    with pytest.raises(SystemExit):
        main(["search"])
    assert "at least one question" in capsys.readouterr().err


def test_a_failing_retriever_shows_its_error():
    class Broken:
        def search(self, text, scope, limit):
            raise RuntimeError("encoder service unreachable")

    tool = diagnostic(FixedPlanner(plan()))
    tool.search.visual = Broken()
    report = tool.run("When did someone enter?", ADMIN)
    visual = report["retrievers"]["dense_visual"]
    assert visual["skipped"] == "retriever unavailable or incompatible"
    assert visual["error"] == "RuntimeError: encoder service unreachable"
