"""R12 question workflow and its stream, on the R03 synthetic corpus with scripted models."""

import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from chat_model import chat_model
from pydantic import ValidationError
from test_agent_tools import CALLER, Captions, ScriptedLLM, Summaries, catalogue, summary
from test_hybrid_retrieval import (
    CAM,
    EVENTS,
    OTHER_CAM,
    T0,
    TRACKS,
    TZ,
    VIDEO,
    build_search,
)

from recallcam_backend.main import create_app
from recallcam_backend.query.agent import AnswerAgent as SdkAnswerAgent
from recallcam_backend.query.investigation import InvestigationRequest, Investigator, Step
from recallcam_backend.query.planner import CameraInfo, QueryPlanner
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval.memory import InMemoryTrackStore
from recallcam_backend.security import TokenService
from recallcam_backend.services import query_history as history
from recallcam_shared.contracts.answer import Answer, AnswerStatus
from recallcam_shared.contracts.query import QueryErrorCode, QueryRejection
from recallcam_shared.contracts.stream import validate_stream
from recallcam_shared.database.models import User
from recallcam_shared.inference.llm import LLMError, LLMErrorCode
from recallcam_shared.settings import Settings

CAMERAS = {
    CAM: CameraInfo("Entrance", "Africa/Tunis"),
    OTHER_CAM: CameraInfo("Parking", "Africa/Tunis"),
}
QUESTION = "When did a person with a red backpack enter?"
TEXT = "A person with a red backpack enters at 10:00:00 [c1]."


def AnswerAgent(llm, **options):  # noqa: N802 - the SDK agent, driven by a scripted chat fake
    return SdkAnswerAgent(chat_model(llm), **options)


class PlannerLLM:
    def __init__(self, reply=None, **draft):
        base = {"question_type": "Q1", "search_text": "person with a red backpack entering"}
        self.reply, self.seen = reply or json.dumps(base | draft), []

    def complete_json(self, *, system, user, json_schema):
        self.seen.append(json.loads(user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def investigator(planner=None, llm=None, **changes):
    data = dict(
        planner=QueryPlanner(planner or PlannerLLM()),
        agent=AnswerAgent(llm or ScriptedLLM(TEXT)),
        ranker=Ranker(build_search()),
        catalogue=catalogue,
        cameras=lambda: CAMERAS,
        default_timezone="Africa/Tunis",
        captions=Captions(),
        now=lambda: T0 + timedelta(days=3),
    )
    return Investigator(**(data | changes))


def ask(service, question=QUESTION, **limits):
    steps = []
    request = InvestigationRequest(question=question, purpose="Test", **limits)
    return service.run(request, CALLER, lambda step, *_: steps.append(step)), steps


def day(start=0, end=24):
    midnight = datetime(T0.year, T0.month, T0.day, tzinfo=TZ)
    return dict(
        t_start_abs=midnight + timedelta(hours=start), t_end_abs=midnight + timedelta(hours=end)
    )


def test_question_becomes_a_cited_answer_with_progress():
    answer, steps = ask(investigator())
    assert answer.status == AnswerStatus.ANSWERED and answer.citations[0].video_id == VIDEO
    assert steps == [Step.PLANNING, Step.SEARCHING, Step.WRITING]


def test_progress_reports_tools_and_corrections():
    llm = ScriptedLLM(("search_chunks", {"text": "red backpack"}), "No citation.", TEXT)
    _, steps = ask(investigator(llm=llm))
    assert steps[2:] == [Step.WRITING, Step.LOOKING_CLOSER, Step.WRITING, Step.CORRECTING]


def test_selected_cameras_limit_the_planner_and_the_search():
    planner = PlannerLLM()
    answer, _ = ask(investigator(planner), camera_ids=[CAM])
    assert [c["name"] for c in planner.seen[0]["available_cameras"]] == ["Entrance"]
    assert answer.plan.camera_ids == [CAM]


def test_selected_day_is_the_day_of_the_question():
    # Asked three days later: the clock times belong to the selected day.
    planner = PlannerLLM(time_expression="between 9:00 and 11:00")
    answer, _ = ask(investigator(planner), **day())
    assert answer.plan.time_range.t_start_abs == T0 - timedelta(hours=1)
    assert answer.plan.time_range.t_end_abs == T0 + timedelta(hours=1)


def test_selected_period_applies_when_the_question_has_no_time():
    planner = PlannerLLM(question_type="Q3", aggregation="summary")
    # c1 is a summary without its text here; c2 is the clip whose caption shows the backpack.
    llm = ScriptedLLM("A person with a red backpack enters [c2].")
    answer, _ = ask(investigator(planner, llm), "Summarize this period", **day(10, 12))
    assert answer.plan.time_range.t_start_abs == T0


@pytest.mark.parametrize(
    ("limits", "draft", "code"),
    [
        (day(10, 12), {"time_expression": "after 15:00"}, QueryErrorCode.UNRESOLVED_TIME),
        ({"camera_ids": [CAM, uuid4()]}, {}, QueryErrorCode.UNKNOWN_CAMERA),
    ],
)
def test_impossible_limits_are_explained(limits, draft, code):
    result, steps = ask(investigator(PlannerLLM(**draft)), **limits)
    assert isinstance(result, QueryRejection) and result.code == code
    assert Step.WRITING not in steps


def test_unpublished_index_is_not_an_absence():
    llm = ScriptedLLM(("search_chunks", {"text": "person entering"}), "NOT_FOUND")
    result, steps = ask(
        investigator(llm=llm, catalogue=lambda: catalogue(None)), "Quand est-il entré ?"
    )
    assert isinstance(result, Answer) and result.status == AnswerStatus.NOT_FOUND
    assert result.count is None and not result.citations
    assert "ne signifie pas" in result.text
    assert Step.WRITING in steps and result.tool_calls


def test_camera_without_index_still_reaches_the_model_and_tools():
    llm = ScriptedLLM(("search_chunks", {"text": "person entering"}), "NOT_FOUND")
    result, _ = ask(investigator(llm=llm), camera_ids=[OTHER_CAM])
    assert isinstance(result, Answer) and result.status == AnswerStatus.NOT_FOUND
    assert result.count is None and result.tool_calls


def test_a_summary_question_starts_from_the_stored_summaries():
    """The planner gives a summary question no search text, so every retriever is skipped."""
    planner = PlannerLLM(question_type="Q3", aggregation="summary", search_text=None)
    llm = ScriptedLLM("One person entered and one left [c1].")
    stored = Summaries(summary(level="TEN_MINUTES"))
    answer, _ = ask(investigator(planner, llm, summaries=stored), "Summarize it", **day())
    evidence = json.loads(llm.seen[0][1].content)["evidence"]
    assert [clip["caption"] for clip in evidence] == ["One person entered and one left."]
    assert answer.status == AnswerStatus.ANSWERED and answer.tool_calls == []


def test_a_short_period_comes_with_everyone_followed():
    llm = ScriptedLLM(TEXT, TEXT)
    service = investigator(llm=llm, tracks=InMemoryTrackStore(TRACKS, EVENTS))
    minute = dict(t_start_abs=T0, t_end_abs=T0 + timedelta(minutes=1))
    answer, _ = ask(service, **minute)
    assert answer.status == AnswerStatus.ANSWERED
    ask(service)  # without a period
    shown, long = (json.loads(seen[1].content) for seen in llm.seen)
    assert [t["tracking"].split(",")[0] for t in shown["tracks"]] == ["person", "car", "person"]
    assert "10:00:03 ENTRY" in shown["tracks"][0]["tracking"]
    assert "tracks" not in long


def test_sensitive_question_never_reaches_a_model():
    planner = PlannerLLM()
    result, _ = ask(investigator(planner), "Find the muslim man")
    assert result.code == QueryErrorCode.SENSITIVE_ATTRIBUTE and planner.seen == []


@pytest.mark.parametrize(
    "body",
    [
        {"question": "   "},
        {"question": "x" * 1001},
        {"question": "q", "t_start_abs": T0},
        {"question": "q", "t_start_abs": T0, "t_end_abs": T0},
        {"question": "q", "role": "administrator"},
        {"question": "q", "purpose": " "},
    ],
)
def test_invalid_requests_are_refused(body):
    with pytest.raises(ValidationError):
        InvestigationRequest(**({"purpose": "Test"} | body))


# --- HTTP ------------------------------------------------------------------


def call(service, method="POST", path="/api/queries", body=None, rows=()):
    """HTTP only. Durable records are tested with PostgreSQL in test_query_history.py."""
    if body:
        body = {"purpose": "Test"} | body

    async def run():
        key = "test-only-key-for-the-investigation-stream"
        app = create_app(Settings(_env_file=None, jwt_signing_key=key))
        app.state.investigator = service
        user = User(user_id=CALLER.user_id, role="operator", is_active=True, auth_version=1)
        session = MagicMock()
        session.get.return_value = user
        session.execute.return_value.all.return_value = list(rows)
        session.scalars.return_value = []
        app.state.session_factory = lambda: nullcontext(session)
        app.state.tokens = TokenService(app.state.settings)
        token, _ = app.state.tokens.create(user)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(
                method, path, json=body, headers={"Authorization": f"Bearer {token}"}
            )

    return asyncio.run(run())


def events(response):
    return [json.loads(line) for line in response.text.splitlines()]


def test_stream_sends_steps_then_the_answer_with_recording_names():
    row = (
        MagicMock(video_id=VIDEO, title="Morning", recording_timezone="Africa/Tunis"),
        MagicMock(),
    )
    row[0].title, row[1].name = "Morning", "Entrance"
    response = call(investigator(), body={"question": QUESTION}, rows=[row])
    assert response.headers["content-type"] == "application/x-ndjson"
    sent = events(response)
    validate_stream(sent)  # the whole stream follows contract 1.0
    assert [e.get("step") for e in sent[:3]] == ["planning", "searching", "writing"]
    assert sent[1]["language"] == "en"
    assert sent[-1]["type"] == "answer" and sent[-1]["answer"]["text"] == TEXT
    assert sent[-1]["recordings"][str(VIDEO)]["camera_name"] == "Entrance"
    assert "tool_calls" not in sent[-1]["answer"]


@pytest.fixture(autouse=True)
def no_records(monkeypatch):
    monkeypatch.setattr(history, "open_question", lambda *_: uuid4())
    monkeypatch.setattr(history, "close_question", lambda *_: None)


@pytest.mark.parametrize(
    ("error", "expected", "code"),
    [
        (LLMError(LLMErrorCode.UNAVAILABLE, "secret host"), "language model", "LLM_UNAVAILABLE"),
        (LLMError(LLMErrorCode.REJECTED, "secret host"), "language model", "LLM_ERROR"),
        (RuntimeError("secret host"), "could not be processed", "INTERNAL_ERROR"),
    ],
)
def test_stream_ends_with_a_safe_error(error, expected, code):
    response = call(investigator(PlannerLLM(error)), body={"question": QUESTION})
    final = validate_stream(events(response))[-1]
    assert final.type == "error" and final.code == code and expected in response.text
    assert "secret host" not in response.text


def test_rejection_is_streamed():
    response = call(investigator(), body={"question": "Who is this person?"})
    assert events(response)[-1]["rejection"]["code"] == "SENSITIVE_ATTRIBUTE"


def test_api_says_when_questions_are_unavailable():
    assert call(None, body={"question": QUESTION}).status_code == 503
    status = call(None, "GET", "/api/queries/status").json()
    assert status["available"] is False and "initialized" in status["message"]
    assert call(investigator(), "GET", "/api/queries/status").json()["available"] is True


def test_interface_sample_follows_the_contract():
    path = Path(__file__).parents[1] / "front" / "src" / "lib" / "sample-investigation.json"
    turns = json.loads(path.read_text(encoding="utf-8"))["turns"]
    for turn in turns:
        answer = Answer.model_validate(turn["answer"])
        clips = [*answer.citations, *answer.other_evidence]
        assert {str(c.video_id) for c in clips} <= set(turn["recordings"])
    assert {turn["answer"]["status"] for turn in turns} == {"ANSWERED", "NOT_FOUND"}
