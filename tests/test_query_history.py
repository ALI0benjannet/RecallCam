"""R13 history, feedback, export and audit on a disposable PostgreSQL database.

The corpus is synthetic, the models are scripted and the object store is a fixture.
"""

import asyncio
import io
import json
import re
import shutil
import subprocess
import time
import zipfile
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select
from test_hybrid_retrieval import CAM, OTHER_CAM, T0, VIDEO
from test_investigation import QUESTION, TEXT, PlannerLLM, ScriptedLLM, investigator

from recallcam_backend.main import create_app
from recallcam_backend.query.investigation import InvestigationRequest
from recallcam_backend.routes import queries
from recallcam_backend.security import TokenService
from recallcam_backend.services import evidence_export, query_history
from recallcam_shared.contracts.answer import ToolOutcome, ToolTrace
from recallcam_shared.database.models import (
    AuditEvent,
    Camera,
    QueryClip,
    QueryLog,
    QueryToolCall,
    User,
    Video,
)
from recallcam_shared.inference.llm import LLMError, LLMErrorCode
from recallcam_shared.recording_deletion import mark_for_deletion
from recallcam_shared.settings import Settings

BODY = {"question": QUESTION, "purpose": "Lost backpack report"}


class Api:
    def __init__(self, factory, tmp_path):
        settings = Settings(
            _env_file=None, jwt_signing_key="k" * 40, data_dir=tmp_path, upload_max_bytes=1000
        )
        self.factory, self.app = factory, create_app(settings)
        self.app.state.session_factory = factory
        self.app.state.tokens = TokenService(settings)
        self.app.state.investigator = investigator()
        self.users = {}
        with factory() as session:
            for name, role in (
                ("operator", "operator"),
                ("colleague", "operator"),
                ("supervisor", "supervisor"),
            ):
                user = User(
                    email=f"{name}-{uuid4()}@test.invalid",
                    display_name=name.title(),
                    password_hash="fixture",
                    role=role,
                )
                session.add(user)
                self.users[name] = user
            session.add(Camera(camera_id=CAM, name="Entrance / A", timezone="Africa/Tunis"))
            session.add(Camera(camera_id=OTHER_CAM, name="Parking", timezone="Africa/Tunis"))
            session.flush()
            session.add(
                Video(
                    video_id=VIDEO,
                    camera_id=CAM,
                    title="Morning",
                    original_filename="t.mp4",
                    content_type="video/mp4",
                    expected_byte_size=8,
                    byte_size=8,
                    sha256="a" * 64,
                    source_bucket="b",
                    object_key="k",
                    upload_state="ready",
                    metadata_state="ready",
                    recording_start=T0,
                    recording_end=T0 + timedelta(minutes=2),
                    recording_timezone="Africa/Tunis",
                )
            )
            session.commit()

    def __call__(self, user, method, path="", **kwargs):
        async def run():
            token, _ = self.app.state.tokens.create(self.users[user])
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(
                    method,
                    f"/api/queries{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    **kwargs,
                )

        return asyncio.run(run())

    def ask(self, user="operator", **changes):
        response = self(user, "POST", json=BODY | changes)
        assert response.status_code == 200, response.text
        return json.loads(response.text.splitlines()[-1])

    def delete_recording(self):
        with self.factory() as session:
            mark_for_deletion(session, session.get(Video, VIDEO), actor_id=None)
            session.commit()


@pytest.fixture
def api(database, tmp_path):
    return Api(database, tmp_path)


def test_question_answer_clips_and_tools_are_recorded(api):
    api.app.state.investigator = investigator(
        llm=ScriptedLLM(("search_chunks", {"text": "red backpack"}), TEXT)
    )
    event = api.ask()
    with api.factory() as session:
        row = session.get(QueryLog, UUID(event["query_id"]))
        assert (row.status, row.text) == ("ANSWERED", TEXT)
        assert (row.purpose, row.user_id) == (BODY["purpose"], api.users["operator"].user_id)
        assert row.finished_at and row.plan["question"] == QUESTION
        clips = session.scalars(select(QueryClip).where(QueryClip.query_id == row.query_id)).all()
        shown = [*event["answer"]["citations"], *event["answer"]["other_evidence"]]
        assert {c.clip_id for c in clips} == {c["id"] for c in shown}
        assert [c.clip_id for c in clips if c.cited] == ["c1"]
        assert session.scalar(select(QueryToolCall.name)) == "search_chunks"


def test_stored_question_reads_like_the_live_answer(api):
    event = api.ask()
    stored = api("operator", "GET", f"/{event['query_id']}").json()
    live = {k: v for k, v in event["answer"].items() if k != "schema_version"}
    assert stored["outcome"]["answer"] == live
    assert stored["outcome"]["recordings"] == event["recordings"]
    assert stored["tool_calls"] is None  # audit detail
    audited = api("supervisor", "GET", f"/{event['query_id']}").json()
    assert audited["tool_calls"] == [] and audited["user_name"] == "Operator"


def test_rejections_and_failures_are_recorded(api):
    assert api.ask(question="Find the muslim man")["type"] == "rejection"
    api.app.state.investigator = investigator(
        PlannerLLM(LLMError(LLMErrorCode.UNAVAILABLE, "secret host"))
    )
    assert api.ask()["type"] == "error"
    items = api("operator", "GET").json()["items"]
    assert [i["status"] for i in items] == ["ERROR", "REJECTED"]
    outcome = api("operator", "GET", f"/{items[1]['query_id']}").json()["outcome"]
    assert outcome["rejection"]["code"] == "SENSITIVE_ATTRIBUTE"
    with api.factory() as session:
        assert not any("secret" in (t or "") for t in session.scalars(select(QueryLog.text)))


def test_a_stopped_question_keeps_its_tools_but_no_text(api):
    trace = ToolTrace(
        name="search_chunks",
        arguments='{"text": "red"}',
        outcome=ToolOutcome.OK,
        evidence_ids=[],
        latency_ms=3,
    )
    with api.factory() as session:
        query_id = query_history.open_question(
            session, InvestigationRequest(**BODY), api.users["operator"].user_id
        )
    query_history.close_question(api.factory, query_id, query_history.Stopped("Stopped.", [trace]))
    item = api("operator", "GET").json()["items"][0]
    assert item["status"] == "CANCELLED"
    detail = api("supervisor", "GET", f"/{query_id}").json()
    assert detail["outcome"] == {"type": "cancelled", "message": "Stopped."}
    assert [t["name"] for t in detail["tool_calls"]] == ["search_chunks"]


def test_no_answer_is_shown_when_it_cannot_be_logged(api, monkeypatch):
    def broken(*_):
        raise RuntimeError("disk")

    monkeypatch.setattr(query_history, "_save_answer", broken)
    event = api.ask()
    assert event["type"] == "error" and "answer" not in event
    assert api("operator", "GET").json()["items"][0]["status"] == "ERROR"


def test_purpose_is_required(api):
    for purpose in (None, "  ", "ab"):
        assert api("operator", "POST", json=BODY | {"purpose": purpose}).status_code == 422
    assert api("operator", "GET").json()["total"] == 0


def test_users_see_their_questions_and_supervisors_all(api):
    query_id = api.ask()["query_id"]
    assert api("colleague", "GET").json()["total"] == 0
    assert api("colleague", "GET", f"/{query_id}").status_code == 404
    feedback = {"target": "answer", "verdict": "wrong"}
    assert api("colleague", "PUT", f"/{query_id}/feedback", json=feedback).status_code == 404
    assert api("colleague", "GET", params={"scope": "everyone"}).status_code == 403
    assert api("supervisor", "GET").json()["total"] == 0
    everyone = {"scope": "everyone", "search": "operat"}
    found = api("supervisor", "GET", params=everyone).json()
    assert found["total"] == 1 and found["items"][0]["purpose"] == BODY["purpose"]
    assert api("supervisor", "GET", params=everyone | {"search": "100%"}).json()["total"] == 0


def test_feedback_is_changed_and_withdrawn(api):
    query_id = api.ask()["query_id"]

    def give(target, verdict):
        body = {"target": target, "verdict": verdict}
        return api("operator", "PUT", f"/{query_id}/feedback", json=body).status_code

    assert [give("c1", "wrong"), give("c1", "correct"), give("answer", "correct")] == [204] * 3
    stored = api("operator", "GET", f"/{query_id}").json()
    assert stored["feedback"] == {"answer": "correct", "c1": "correct"}
    assert give("answer", None) == 204
    assert api("operator", "GET", f"/{query_id}").json()["feedback"] == {"c1": "correct"}
    assert api("supervisor", "GET", f"/{query_id}").json()["feedback"] == {}
    assert give("c99", "wrong") == 404 and give("c1", "maybe") == 422


def test_feedback_needs_an_answer(api):
    query_id = api.ask(question="Find the muslim man")["query_id"]
    body = {"target": "answer", "verdict": "wrong"}
    assert api("operator", "PUT", f"/{query_id}/feedback", json=body).status_code == 409


def test_deleting_a_recording_erases_what_answers_say_about_it(api):
    query_id = api.ask()["query_id"]
    api.delete_recording()
    stored = api("operator", "GET", f"/{query_id}").json()
    answer = stored["outcome"]["answer"]
    assert stored["evidence_removed"] and answer["text"] == ""
    assert stored["outcome"]["recordings"] == {}
    # The audit still knows which clips were returned (P5).
    assert answer["citations"][0]["video_id"] == str(VIDEO)
    assert answer["citations"][0]["caption"] is None
    assert "backpack walks" not in json.dumps(stored)
    with api.factory() as session:
        assert not any(session.scalars(select(QueryClip.record)))


def test_recording_deleted_during_the_question_is_not_shown(api):
    api.delete_recording()  # the fixture index still returns its clips
    event = api.ask()
    assert event["type"] == "error" and "deleted" in event["message"]
    with api.factory() as session:
        assert session.scalar(select(func.count()).select_from(QueryClip)) == 0


# --- Export ----------------------------------------------------------------


@pytest.fixture
def storage(monkeypatch):
    class Store:
        def __init__(self, settings):
            pass

        def download(self, bucket, key, destination, max_bytes):
            assert (bucket, key, max_bytes) == ("b", "k", 8)
            destination.write_bytes(b"original")

    cuts = []

    def cut(source, output, start, end, settings, deadline):
        assert source.read_bytes() == b"original"
        cuts.append((start, end))
        output.write_bytes(b"clip")

    monkeypatch.setattr(evidence_export, "S3Storage", Store)
    monkeypatch.setattr(evidence_export, "cut_clip", cut)
    return cuts


def test_supervisor_exports_the_cited_clips_and_it_is_audited(api, storage, tmp_path):
    query_id = api.ask()["query_id"]
    assert api("operator", "POST", f"/{query_id}/export", json={}).status_code == 403
    response = api("supervisor", "POST", f"/{query_id}/export", json={})
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    package = zipfile.ZipFile(io.BytesIO(response.content))
    report = json.loads(package.read("report.json"))
    assert set(package.namelist()) == {"report.json", "c1_Entrance-A_20261217T100000.mp4"}
    assert storage == [(0.0, 10.0)]
    assert report["question"]["asked_by"] == "Operator"
    assert report["exported_by"] == "Supervisor"
    assert report["clips"][0]["source"]["original_sha256"] == "a" * 64
    with api.factory() as session:
        event = session.scalar(
            select(AuditEvent).where(AuditEvent.action == "query.evidence_exported")
        )
        assert event.details == {"clip_ids": ["c1"]}
        assert event.actor_id == api.users["supervisor"].user_id
    assert list((tmp_path / "exports").iterdir()) == []  # no footage stays on disk


def test_export_choices_are_checked(api, storage, tmp_path):
    query_id = api.ask()["query_id"]

    def export(**body):
        return api("supervisor", "POST", f"/{query_id}/export", json=body).status_code

    assert export(clip_ids=["c1", "c2"]) == 200
    assert export(clip_ids=["c99"]) == 404 and export(clip_ids=[]) == 422
    queries._exports.acquire()
    try:
        assert export() == 409
    finally:
        queries._exports.release()
    api.delete_recording()
    assert export() == 409
    assert list((tmp_path / "exports").iterdir()) == []


def test_ffmpeg_cuts_the_cited_seconds(tmp_path):
    binary = Settings(_env_file=None).ffmpeg_binary
    if not shutil.which(binary):
        pytest.skip("FFmpeg is not installed.")
    settings = Settings(_env_file=None, ffmpeg_binary=binary)
    source, output = tmp_path / "source.mp4", tmp_path / "clip.mp4"
    pattern = ["-f", "lavfi", "-i", "testsrc=duration=20:size=161x91:rate=10"]
    encode = ["-vf", "format=yuv444p", "-g", "100", str(source)]
    subprocess.run([binary, "-v", "error", *pattern, *encode], check=True)
    evidence_export.cut_clip(source, output, 7.3, 10.5, settings, time.monotonic() + 60)
    probe = subprocess.run([binary, "-i", str(output)], capture_output=True, text=True)
    seconds = float(re.search(r"Duration: 00:00:([\d.]+)", probe.stderr)[1])
    assert seconds == pytest.approx(3.2, abs=0.11)
