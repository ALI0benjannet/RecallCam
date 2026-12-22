"""R14 synthetic publication/API/worker tests. No real provider, email or model calls."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import delete, select
from test_indexing_worker import Queue
from test_publication import published

from recallcam_backend.main import create_app
from recallcam_backend.routes import watch
from recallcam_backend.security import TokenService
from recallcam_backend.services.watch_rules import compile_rule, visible_notifications
from recallcam_shared.contracts.perception import Event
from recallcam_shared.database.models import (
    Camera,
    EventRecord,
    Notification,
    PublishedIndex,
    User,
    Video,
    WatchEvaluation,
    WatchRule,
)
from recallcam_shared.settings import Settings
from recallcam_shared.standing_queries import RuleInput, eligible_windows
from recallcam_worker.standing_queries import deliver_emails, discover, evaluate_one, send_email


def body(camera_id, **changes):
    return RuleInput(
        name="Entrance watch",
        purpose="Synthetic test",
        camera_id=camera_id,
        event_type="ENTRY",
        include_historical=True,
        **changes,
    )


def test_schedule_is_recording_local_and_supports_overnight_and_weekdays():
    rule = SimpleNamespace(timezone="Africa/Tunis", created_at=datetime(2025, 1, 1, tzinfo=UTC))
    config = body(uuid4(), daily_start="18:00", daily_end="02:00", weekdays=[0])
    start = datetime(2026, 12, 21, 16, tzinfo=UTC)  # Monday, 17:00 Tunis.
    assert eligible_windows(rule, config, start, start + timedelta(hours=12)) == [
        (start + timedelta(hours=1), start + timedelta(hours=9))
    ]
    assert not eligible_windows(
        rule, config, start + timedelta(days=1), start + timedelta(days=1, hours=2)
    )
    restricted = config.model_copy(update={"include_historical": False})
    rule.created_at = start + timedelta(hours=3)
    assert (
        eligible_windows(rule, restricted, start, start + timedelta(hours=12))[0][0]
        == rule.created_at
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"daily_start": "18:00"},
        {"daily_start": "24:00", "daily_end": "02:00"},
        {"weekdays": [1, 1]},
        {"weekdays": []},
        {"min_duration_seconds": 300},
        {"date_start": "2026-12-22", "date_end": "2026-12-21"},
    ],
)
def test_invalid_rules_are_rejected(changes):
    with pytest.raises(ValidationError):
        body(uuid4(), **changes)


def test_sensitive_and_unsupported_semantic_plans_are_rejected():
    camera = SimpleNamespace(camera_id=uuid4(), name="Door", timezone="UTC")
    config = RuleInput(
        name="Description",
        purpose="Testing",
        camera_id=camera.camera_id,
        kind="semantic",
        description="a person enters",
    )
    llm = Mock()
    llm.complete_json.return_value = (
        '{"question_type":"Q4","camera_ids":[],"actions":["enter"],'
        '"aggregation":"none","search_text":"person entering"}'
    )
    assert compile_rule(config, camera, Settings(_env_file=None), llm=llm).camera_ids == [
        camera.camera_id
    ]
    with pytest.raises(HTTPException):
        compile_rule(
            config.model_copy(update={"description": "find people of a particular religion"}),
            camera,
            Settings(_env_file=None),
            llm=llm,
        )


@pytest.fixture
def setup(database):
    claim = published(database, Queue())
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id)
        user = User(
            user_id=uuid4(),
            email=f"watch-{uuid4()}@example.test",
            display_name="Watch owner",
            password_hash="unused",
            role="supervisor",
            is_active=True,
        )
        session.add(user)
        session.flush()
        config = body(video.camera_id)
        plan = compile_rule(config, session.get(Camera, video.camera_id), Settings(_env_file=None))
        rule = WatchRule(
            user_id=user.user_id,
            camera_id=video.camera_id,
            name=config.name,
            timezone="UTC",
            version=1,
            configuration=config.model_dump(mode="json"),
            plan=plan.model_dump(mode="json", by_alias=True),
            created_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(rule)
        session.flush()
        event = Event(
            producer_version="fixture/1",
            event_id=uuid4(),
            event_type="ENTRY",
            track_id=1,
            t=2,
            t_abs=video.recording_start + timedelta(seconds=2),
            confidence=0.9,
            chunk_ids=[f"{video.video_id}-000000"],
            configuration_id=uuid4(),
            line_id=uuid4(),
            video_id=video.video_id,
            camera_id=video.camera_id,
            index_revision_id=claim.context.index_revision_id,
        )
        session.add(
            EventRecord(
                event_id=event.event_id,
                video_id=video.video_id,
                camera_id=video.camera_id,
                index_revision_id=claim.context.index_revision_id,
                configuration_id=event.configuration_id,
                event_type="ENTRY",
                track_id=1,
                t_abs=event.t_abs,
                confidence=event.confidence,
                line_id=event.line_id,
                record=event.model_dump(mode="json", by_alias=True),
            )
        )
        return SimpleNamespace(
            rule_id=rule.rule_id,
            user_id=user.user_id,
            video_id=video.video_id,
            revision_id=claim.context.index_revision_id,
            camera_id=video.camera_id,
        )


def test_publication_evaluated_once_and_unread_then_recent_read_history(
    database, setup, monkeypatch
):
    monkeypatch.setattr("recallcam_worker.standing_queries.notify", lambda *a: None)
    settings = Settings(_env_file=None)
    discover(database)
    discover(database)
    assert evaluate_one(database, settings)
    assert not evaluate_one(database, settings)
    with database() as session:
        assert len(list(session.scalars(select(WatchEvaluation)))) == 1
        notification = session.scalar(select(Notification))
        assert notification and notification.read_at is None
        assert notification.evidence["t_start"] <= 2 < notification.evidence["t_end"]
        current = SimpleNamespace(user_id=setup.user_id)
        page = watch.notifications(
            current, session, Response(), page=1, page_size=5, unread_first=True
        )
        assert page["unread_count"] == 1 and page["total"] == 1
        watch.read_notification(notification.notification_id, current, session)
        page = watch.notifications(
            current, session, Response(), page=1, page_size=5, unread_first=True
        )
        assert page["unread_count"] == 0 and len(page["items"]) == 1


@pytest.mark.parametrize(
    "change", ["camera", "schedule", "paused", "role", "unpublished", "before_rule"]
)
def test_ineligible_publications_do_not_run_evaluator(database, setup, change):
    with database.begin() as session:
        rule = session.get(WatchRule, setup.rule_id)
        if change == "camera":
            camera = Camera(name="Other", timezone="UTC")
            session.add(camera)
            session.flush()
            rule.camera_id = camera.camera_id
        elif change == "schedule":
            rule.configuration = {**rule.configuration, "date_start": "2099-01-01"}
        elif change == "paused":
            rule.enabled = False
        elif change == "role":
            session.get(User, setup.user_id).role = "operator"
        elif change == "unpublished":
            session.delete(session.get(PublishedIndex, setup.video_id))
        else:
            rule.created_at = datetime.now(UTC) + timedelta(days=1)
    evaluator = Mock()
    discover(database)
    evaluate_one(database, Settings(_env_file=None), evaluator=evaluator)
    evaluator.assert_not_called()


def test_failed_evaluation_is_not_a_zero_match_and_can_retry(database, setup):
    discover(database)
    evaluator = Mock(side_effect=OSError("private-secret"))
    evaluate_one(database, Settings(_env_file=None), evaluator=evaluator)
    with database() as session:
        row = session.scalar(select(WatchEvaluation))
        assert row.status == "failed" and "private-secret" not in row.last_error
        assert session.scalar(select(Notification)) is None
        watch.retry_rule(setup.rule_id, SimpleNamespace(user_id=setup.user_id), session)
        assert (
            session.get(
                WatchEvaluation, (row.rule_id, row.rule_version, row.index_revision_id)
            ).status
            == "pending"
        )


def test_rule_changed_or_revoked_during_evaluation_discards_results(database, setup):
    discover(database)

    def revoked(*args):
        with database.begin() as session:
            session.get(WatchRule, setup.rule_id).enabled = False
        return [{"match_key": "0" * 64, "text": "must not be delivered"}]

    evaluate_one(database, Settings(_env_file=None), evaluator=revoked)
    with database() as session:
        assert session.scalar(select(Notification)) is None
        assert session.scalar(select(WatchEvaluation)).status == "skipped"


def test_email_is_worker_only_private_and_retried_without_duplicate_in_app(
    database, setup, monkeypatch
):
    monkeypatch.setattr("recallcam_worker.standing_queries.notify", lambda *a: None)
    with database.begin() as session:
        rule = session.get(WatchRule, setup.rule_id)
        rule.configuration = {**rule.configuration, "email_enabled": True}
    discover(database)
    evaluate_one(database, Settings(_env_file=None))
    sender = Mock(side_effect=OSError("private-password"))
    settings = Settings(_env_file=None, smtp_enabled=True)
    deliver_emails(database, settings, sender=sender)
    with database.begin() as session:
        row = session.scalar(select(Notification))
        assert row.email_status == "failed" and "private-password" not in row.email_error
        row.email_next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    sender.side_effect = None
    deliver_emails(database, settings, sender=sender)
    deliver_emails(database, settings, sender=sender)
    assert sender.call_count == 2
    assert sender.call_args.args[1].startswith("watch-")
    with database() as session:
        assert len(list(session.scalars(select(Notification)))) == 1
        assert session.scalar(select(Notification)).email_status == "sent"


def test_smtp_starttls_and_message_contains_no_evidence(monkeypatch):
    server = Mock()
    server.__enter__ = Mock(return_value=server)
    server.__exit__ = Mock(return_value=False)
    monkeypatch.setattr("recallcam_worker.standing_queries.smtplib.SMTP", Mock(return_value=server))
    settings = Settings(
        _env_file=None,
        smtp_host="smtp.test",
        smtp_username="sender@test.example",
        smtp_from_email="sender@test.example",
        smtp_password="secret",
    )
    send_email(settings, "owner@test.example", uuid4())
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("sender@test.example", "secret")
    message = server.send_message.call_args.args[0]
    assert message["To"] == "owner@test.example" and "/notifications" in message.get_content()
    assert "secret" not in message.as_string()


def test_notification_access_and_api_role_policies(database, setup):
    with database() as session:
        assert not list(session.scalars(visible_notifications(uuid4())))

    async def check():
        settings = Settings(
            _env_file=None, jwt_signing_key="test-only-key-for-standing-queries-123456"
        )
        app = create_app(settings)
        app.state.session_factory, app.state.tokens = database, TokenService(settings)
        with database() as session:
            user = session.get(User, setup.user_id)
            token, _ = app.state.tokens.create(user)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as api:
            assert (await api.get("/api/watch-rules")).status_code == 401
            headers = {"Authorization": f"Bearer {token}"}
            assert (await api.get("/api/watch-rules", headers=headers)).status_code == 200
            assert (await api.get("/api/notifications", headers=headers)).json()[
                "unread_count"
            ] == 0
            with database.begin() as session:
                session.get(User, setup.user_id).role = "operator"
            assert (await api.get("/api/watch-rules", headers=headers)).status_code == 403

    asyncio.run(check())


def test_deleting_recording_removes_derived_notifications_and_evaluations(
    database, setup, monkeypatch
):
    monkeypatch.setattr("recallcam_worker.standing_queries.notify", lambda *a: None)
    discover(database)
    evaluate_one(database, Settings(_env_file=None))
    with database.begin() as session:
        session.execute(delete(Video).where(Video.video_id == setup.video_id))
    with database() as session:
        assert session.scalar(select(Notification)) is None
        assert session.scalar(select(WatchEvaluation)) is None


def test_duration_counts_only_time_inside_the_schedule(database, setup, monkeypatch):
    from recallcam_worker.standing_queries import event_matches

    with database.begin() as session:
        video = session.get(Video, setup.video_id)
        row = session.scalar(select(EventRecord))
        raw = {
            **row.record,
            "event_type": "STOP",
            "t": 1,
            "t_abs": (video.recording_start + timedelta(seconds=1)).isoformat(),
            "t_end": 9,
            "t_end_abs": (video.recording_start + timedelta(seconds=9)).isoformat(),
        }
        row.event_type, row.t_abs, row.t_end_abs, row.record = (
            "STOP",
            video.recording_start + timedelta(seconds=1),
            video.recording_start + timedelta(seconds=9),
            raw,
        )
        rule = session.get(WatchRule, setup.rule_id)
    config = RuleInput.model_validate(
        {**rule.configuration, "event_type": "STOP", "min_duration_seconds": 5}
    )
    assert event_matches(
        database,
        rule,
        config,
        video,
        setup.revision_id,
        [(video.recording_start, video.recording_end)],
    )
    assert not event_matches(
        database,
        rule,
        config,
        video,
        setup.revision_id,
        [(video.recording_start + timedelta(seconds=6), video.recording_end)],
    )


def test_replay_of_a_completed_evaluation_does_not_duplicate_notifications(
    database, setup, monkeypatch
):
    monkeypatch.setattr("recallcam_worker.standing_queries.notify", lambda *a: None)
    discover(database)
    evaluate_one(database, Settings(_env_file=None))
    with database.begin() as session:
        row = session.scalar(select(WatchEvaluation))
        row.status, row.next_attempt_at = "pending", datetime.now(UTC)
    evaluate_one(database, Settings(_env_file=None))
    with database() as session:
        assert len(list(session.scalars(select(Notification)))) == 1


def test_expired_running_evaluation_recovers_after_worker_loss(database, setup, monkeypatch):
    monkeypatch.setattr("recallcam_worker.standing_queries.notify", lambda *a: None)
    discover(database)
    with database.begin() as session:
        row = session.scalar(select(WatchEvaluation))
        row.status, row.attempts, row.next_attempt_at = (
            "running",
            1,
            datetime.now(UTC) - timedelta(seconds=1),
        )
    evaluate_one(database, Settings(_env_file=None))
    with database() as session:
        assert session.scalar(select(WatchEvaluation)).status == "completed"
        assert session.scalar(select(Notification)) is not None


@pytest.mark.parametrize("payload", [[], {"token": "invalid"}, {"token": None}])
def test_websocket_requires_valid_first_frame_authentication(payload):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app = create_app(
        Settings(_env_file=None, jwt_signing_key="synthetic-key-with-at-least-32-characters")
    )
    app.state.tokens = TokenService(app.state.settings)
    client = TestClient(app)
    with client.websocket_connect("/api/notifications/live") as ws:
        ws.send_json(payload)
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1008


@pytest.mark.parametrize("invalid", [False, True])
def test_description_search_and_quote_verification_are_scoped(
    database, setup, monkeypatch, invalid
):
    import json

    from recallcam_shared.contracts.query import RankedCandidate
    from recallcam_worker.standing_queries import semantic_matches

    with database() as session:
        rule = session.get(WatchRule, setup.rule_id)
        video = session.get(Video, setup.video_id)
    config = RuleInput.model_validate(
        {
            **rule.configuration,
            "kind": "semantic",
            "description": "a person carries a red backpack",
            "event_type": None,
        }
    )
    candidate = RankedCandidate(
        producer_version="fixture/1",
        candidate_id=uuid4(),
        rank=1,
        score=0.5,
        video_id=video.video_id,
        index_revision_id=setup.revision_id,
        t_start=0,
        t_end=5,
        t_start_abs=video.recording_start,
        t_end_abs=video.recording_start + timedelta(seconds=5),
        clip={
            "producer_version": "fixture/1",
            "camera_id": str(video.camera_id),
            "t_start_abs": video.recording_start.isoformat(),
            "t_end_abs": (video.recording_start + timedelta(seconds=5)).isoformat(),
            "chunk_ids": [f"{video.video_id}-000000"],
        },
        found_by=[{"retriever": "dense_caption", "rank": 1, "score": 0.8}],
    )
    ranker = Mock()
    ranker.rank.return_value = SimpleNamespace(
        results=SimpleNamespace(candidates=[candidate]), skipped={}
    )
    llm = Mock()
    llm.__enter__ = Mock(return_value=llm)
    llm.__exit__ = Mock(return_value=False)
    llm.complete_json.return_value = json.dumps(
        {
            "matches": [
                {
                    "candidate_id": str(uuid4() if invalid else candidate.candidate_id),
                    "confidence": 0.9,
                    "quote": "a person carries a red backpack",
                }
            ]
        }
    )
    monkeypatch.setattr("recallcam_worker.standing_queries.HttpLLMClient", lambda s: llm)
    monkeypatch.setattr("recallcam_worker.standing_queries.configured_search", lambda *a: None)
    monkeypatch.setattr("recallcam_worker.standing_queries.Ranker", lambda *a, **kw: ranker)
    monkeypatch.setattr(
        "recallcam_worker.standing_queries.bounded_captions",
        lambda *a: {"chunk": "a person carries a red backpack"},
    )
    args = (
        database,
        Settings(_env_file=None),
        rule,
        config,
        video,
        setup.revision_id,
        [(video.recording_start, video.recording_end)],
    )
    if invalid:
        with pytest.raises(ValueError, match="unsupported"):
            semantic_matches(*args)
    else:
        assert len(semantic_matches(*args)) == 1
    scope = ranker.rank.call_args.args[2]
    assert scope.revision_ids == frozenset({setup.revision_id})
    assert scope.camera_ids == frozenset({setup.camera_id})


def test_api_create_edit_pause_delete_and_version_conflict(database, setup):
    async def check():
        settings = Settings(
            _env_file=None, jwt_signing_key="synthetic-key-with-at-least-32-characters"
        )
        app = create_app(settings)
        app.state.session_factory, app.state.tokens = database, TokenService(settings)
        with database() as session:
            token, _ = app.state.tokens.create(session.get(User, setup.user_id))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as api:
            payload = body(setup.camera_id).model_dump(mode="json")
            created = await api.post("/api/watch-rules", json=payload)
            assert created.status_code == 201, created.text
            item = created.json()
            path = "/api/watch-rules/" + item["rule_id"]
            assert (
                await api.put(path, json={**payload, "name": "Updated", "expected_version": 1})
            ).status_code == 200
            assert (await api.put(path, json={**payload, "expected_version": 1})).status_code == 409
            assert (await api.patch(path, json={"enabled": False, "expected_version": 2})).json()[
                "enabled"
            ] is False
            assert (await api.delete(path)).status_code == 204
            assert (
                await api.patch(path, json={"enabled": True, "expected_version": 2})
            ).status_code == 404

    asyncio.run(check())


def test_semantic_caption_crossing_schedule_boundary_is_not_used(database, setup, monkeypatch):
    from recallcam_shared.database.models import CaptionOutputRecord
    from recallcam_worker.standing_queries import bounded_captions

    with database.begin() as session:
        video = session.get(Video, setup.video_id)
        chunks = [f"{video.video_id}-{i:06d}" for i in range(2)]
        for chunk, a, b in [(chunks[0], 1, 4), (chunks[1], -1, 2)]:
            session.add(
                CaptionOutputRecord(
                    index_revision_id=setup.revision_id,
                    chunk_id=chunk,
                    video_id=video.video_id,
                    camera_id=video.camera_id,
                    t_start_abs=video.recording_start + timedelta(seconds=a),
                    t_end_abs=video.recording_start + timedelta(seconds=b),
                    record={},
                )
            )
    store = Mock()
    store.captions.return_value = {chunks[0]: "supported"}
    monkeypatch.setattr("recallcam_worker.standing_queries.PostgresCaptions", lambda f: store)
    candidate = SimpleNamespace(
        index_revision_id=setup.revision_id,
        video_id=video.video_id,
        clip=SimpleNamespace(chunk_ids=chunks),
        t_start_abs=video.recording_start,
        t_end_abs=video.recording_start + timedelta(seconds=5),
    )
    assert bounded_captions(database, candidate, candidate.t_start_abs, candidate.t_end_abs) == {
        chunks[0]: "supported"
    }
    assert store.captions.call_args.args[1] == [chunks[0]]
