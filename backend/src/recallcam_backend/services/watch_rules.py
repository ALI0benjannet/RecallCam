"""R14 request-time rule configuration, ownership and notification visibility."""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select

from recallcam_backend.query.planner import CameraInfo, PlanningContext, QueryPlanner
from recallcam_backend.query.planner.sensitive import find_sensitive
from recallcam_backend.services.audit import record_audit
from recallcam_shared.contracts.query import Aggregation, QueryPlan, QueryRejection, QuestionType
from recallcam_shared.database.models import (
    Camera,
    Notification,
    PublishedIndex,
    Video,
    WatchEvaluation,
    WatchRule,
)
from recallcam_shared.inference.llm import HttpLLMClient, LLMError
from recallcam_shared.standing_queries import RuleInput


def owned_rule(session, rule_id, user_id, *, lock=False):
    row = session.scalar(
        select(WatchRule)
        .where(WatchRule.rule_id == rule_id, WatchRule.user_id == user_id)
        .with_for_update()
        if lock
        else select(WatchRule).where(WatchRule.rule_id == rule_id, WatchRule.user_id == user_id)
    )
    if row is None:
        raise HTTPException(404, "Watch rule not found.")
    return row


def compile_rule(body: RuleInput, camera, settings, *, llm=None):
    if find_sensitive(body.description):
        raise HTTPException(422, "Rules cannot target sensitive attributes or identity.")
    if body.kind == "event":
        return QueryPlan(
            producer_version="r14-rules/1.0",
            question=body.name,
            language="en",
            question_type=QuestionType.EVENT_SEARCH,
            camera_ids=[camera.camera_id],
            event_types=[body.event_type],
            subjects=[body.subject] if body.subject else [],
        )
    try:
        if llm is None:
            with HttpLLMClient(settings) as client:
                return compile_rule(body, camera, settings, llm=client)
        plan = QueryPlanner(llm).plan(
            "Find moments where " + body.description,
            PlanningContext(
                now=datetime.now(UTC),
                default_timezone=camera.timezone,
                cameras={camera.camera_id: CameraInfo(camera.name, camera.timezone)},
            ),
        )
    except LLMError:
        raise HTTPException(
            503, "The description could not be planned. Check the LLM and try again."
        ) from None
    if isinstance(plan, QueryRejection):
        raise HTTPException(422, plan.message)
    if plan.time_range is not None:
        raise HTTPException(
            422,
            "Set recording dates and daily times in the schedule fields, not in the description.",
        )
    if plan.question_type in (
        QuestionType.COUNTING,
        QuestionType.RANGE_SUMMARY,
        QuestionType.CROSS_CAMERA,
    ):
        raise HTTPException(
            422,
            "Describe an occurrence, rather than a count, summary or cross-camera query.",
        )
    return QueryPlan.model_validate(
        plan.model_dump(by_alias=True)
        | {"camera_ids": [camera.camera_id], "question_type": "Q4", "aggregation": Aggregation.NONE}
    )


def save_rule(session, body, current, settings, *, rule_id=None, expected_version=None):
    camera = session.get(Camera, body.camera_id)
    if camera is None:
        raise HTTPException(422, "Choose an existing camera.")
    plan = compile_rule(body, camera, settings)
    row = (
        owned_rule(session, rule_id, current.user_id, lock=True)
        if rule_id
        else WatchRule(user_id=current.user_id, version=1)
    )
    if rule_id and row.version != expected_version:
        raise HTTPException(409, "The rule changed. Reload before saving.")
    if rule_id:
        row.version += 1
    row.camera_id, row.timezone, row.name, row.enabled = (
        camera.camera_id,
        camera.timezone,
        body.name,
        body.enabled,
    )
    row.configuration, row.plan = body.model_dump(mode="json"), plan.model_dump(
        mode="json", by_alias=True
    )
    session.add(row)
    session.flush()
    record_audit(
        session,
        actor_id=current.user_id,
        action="watch_rule.updated" if rule_id else "watch_rule.created",
        resource_type="watch_rule",
        resource_id=str(row.rule_id),
        details={"version": row.version, "name": row.name},
    )
    session.commit()
    return describe_rule(session, row)


def describe_rule(session, row):
    last = session.scalar(
        select(WatchEvaluation)
        .where(WatchEvaluation.rule_id == row.rule_id, WatchEvaluation.rule_version == row.version)
        .order_by(WatchEvaluation.updated_at.desc())
        .limit(1)
    )
    return {
        **row.configuration,
        "enabled": row.enabled,
        "rule_id": row.rule_id,
        "version": row.version,
        "timezone": row.timezone,
        "created_at": row.created_at,
        "last_evaluation": (
            {
                "status": last.status,
                "matches": last.matches,
                "error": last.last_error,
                "at": last.updated_at,
            }
            if last
            else None
        ),
    }


def visible_notifications(user_id):
    return (
        select(Notification)
        .join(Video, Video.video_id == Notification.video_id)
        .join(PublishedIndex, PublishedIndex.video_id == Video.video_id)
        .where(
            Notification.user_id == user_id,
            Video.upload_state == "ready",
            Video.metadata_state == "ready",
            PublishedIndex.index_revision_id == Notification.index_revision_id,
        )
    )


def describe_notification(session, row):
    rule, video = session.get(WatchRule, row.rule_id), session.get(Video, row.video_id)
    return {
        "notification_id": row.notification_id,
        "rule_id": row.rule_id,
        "rule_name": row.evidence.get("rule_name", rule.name),
        "video_id": row.video_id,
        "video_title": video.title,
        "timezone": rule.timezone,
        "created_at": row.created_at,
        "read_at": row.read_at,
        "email_status": row.email_status,
        "email_error": row.email_error,
        "evidence": row.evidence,
    }
