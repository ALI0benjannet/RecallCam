"""R14 user requests. Scheduling, evaluation and email sending run only in the worker."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import UUID

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import case, func, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from recallcam_backend.dependencies import CurrentUser, DatabaseSession
from recallcam_backend.security import require_permission
from recallcam_backend.services.audit import record_audit
from recallcam_backend.services.watch_rules import (
    describe_notification,
    describe_rule,
    owned_rule,
    save_rule,
    visible_notifications,
)
from recallcam_shared.contracts.access import ROLE_PERMISSIONS, Permission, Role
from recallcam_shared.database.models import Notification, User, WatchEvaluation, WatchRule
from recallcam_shared.standing_queries import CHANNEL_PREFIX, RuleInput, RuleToggle, RuleUpdate

router = APIRouter(tags=["standing queries"])


@router.get("/watch-rules")
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def list_rules(
    request: Request, response: Response, current: CurrentUser, session: DatabaseSession
):
    response.headers["Cache-Control"] = "no-store"
    rows = session.scalars(
        select(WatchRule)
        .where(WatchRule.user_id == current.user_id)
        .order_by(WatchRule.created_at.desc())
        .limit(100)
    )
    settings = request.app.state.settings
    return {
        "items": [describe_rule(session, row) for row in rows],
        "evaluation_enabled": settings.standing_queries_enabled,
        "email_enabled": settings.smtp_enabled,
    }


@router.post("/watch-rules", status_code=201)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def create_rule(body: RuleInput, request: Request, current: CurrentUser, session: DatabaseSession):
    if (
        session.scalar(
            select(func.count()).select_from(WatchRule).where(WatchRule.user_id == current.user_id)
        )
        or 0
    ) >= 100:
        raise HTTPException(
            409, "The 100-rule account limit was reached. Remove an unused rule first."
        )
    return save_rule(session, body, current, request.app.state.settings)


@router.put("/watch-rules/{rule_id}")
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def update_rule(
    rule_id: UUID,
    body: RuleUpdate,
    request: Request,
    current: CurrentUser,
    session: DatabaseSession,
):
    owned_rule(session, rule_id, current.user_id)
    return save_rule(
        session,
        RuleInput.model_validate(body.model_dump(exclude={"expected_version"})),
        current,
        request.app.state.settings,
        rule_id=rule_id,
        expected_version=body.expected_version,
    )


@router.patch("/watch-rules/{rule_id}")
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def toggle_rule(rule_id: UUID, body: RuleToggle, current: CurrentUser, session: DatabaseSession):
    row = owned_rule(session, rule_id, current.user_id, lock=True)
    if row.version != body.expected_version:
        raise HTTPException(409, "The rule changed. Reload before saving.")
    row.enabled = body.enabled
    record_audit(
        session,
        actor_id=current.user_id,
        action="watch_rule.toggled",
        resource_type="watch_rule",
        resource_id=str(rule_id),
        details={"enabled": row.enabled},
    )
    session.commit()
    return describe_rule(session, row)


@router.post("/watch-rules/{rule_id}/retry", status_code=204)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def retry_rule(rule_id: UUID, current: CurrentUser, session: DatabaseSession):
    row = owned_rule(session, rule_id, current.user_id, lock=True)
    for evaluation in session.scalars(
        select(WatchEvaluation)
        .where(
            WatchEvaluation.rule_id == rule_id,
            WatchEvaluation.rule_version == row.version,
            WatchEvaluation.status == "failed",
        )
        .with_for_update()
    ):
        evaluation.status, evaluation.attempts, evaluation.last_error = "pending", 0, None
        evaluation.next_attempt_at = datetime.now(UTC)
    record_audit(
        session,
        actor_id=current.user_id,
        action="watch_rule.retry_requested",
        resource_type="watch_rule",
        resource_id=str(rule_id),
    )
    session.commit()
    return Response(status_code=204)


@router.delete("/watch-rules/{rule_id}", status_code=204)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def delete_rule(rule_id: UUID, current: CurrentUser, session: DatabaseSession):
    row = owned_rule(session, rule_id, current.user_id, lock=True)
    record_audit(
        session,
        actor_id=current.user_id,
        action="watch_rule.deleted",
        resource_type="watch_rule",
        resource_id=str(rule_id),
        details={"name": row.name},
    )
    session.delete(row)
    session.commit()
    return Response(status_code=204)


@router.get("/notifications")
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def notifications(
    current: CurrentUser,
    session: DatabaseSession,
    response: Response,
    page: int = Query(1, ge=1),
    page_size: int = Query(5, ge=1, le=50),
    unread_first: bool = True,
):
    response.headers["Cache-Control"] = "no-store"
    query = visible_notifications(current.user_id)
    unread = (
        session.scalar(
            select(func.count()).select_from(query.where(Notification.read_at.is_(None)).subquery())
        )
        or 0
    )
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    if unread_first:
        query = query.order_by(case((Notification.read_at.is_(None), 0), else_=1))
    rows = session.scalars(
        query.order_by(Notification.created_at.desc(), Notification.notification_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        "unread_count": unread,
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [describe_notification(session, r) for r in rows],
    }


@router.post("/notifications/read", status_code=204)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def read_all_notifications(current: CurrentUser, session: DatabaseSession):
    for row in session.scalars(
        visible_notifications(current.user_id)
        .where(Notification.read_at.is_(None))
        .with_for_update(of=Notification)
    ):
        row.read_at = datetime.now(UTC)
    session.commit()
    return Response(status_code=204)


@router.post("/notifications/{notification_id}/read", status_code=204)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def read_notification(notification_id: UUID, current: CurrentUser, session: DatabaseSession):
    row = session.scalar(
        visible_notifications(current.user_id)
        .where(Notification.notification_id == notification_id)
        .with_for_update(of=Notification)
    )
    if row is None:
        raise HTTPException(404, "Notification not found or evidence unavailable.")
    row.read_at = row.read_at or datetime.now(UTC)
    session.commit()
    return Response(status_code=204)


def socket_user(app, token):
    user_id, version = app.state.tokens.validate(token)
    with app.state.session_factory() as session:
        user = session.get(User, user_id)
        if (
            not user
            or not user.is_active
            or user.auth_version != version
            or Permission.STANDING_QUERIES_MANAGE not in ROLE_PERMISSIONS[Role(user.role)]
        ):
            raise HTTPException(403, "Notification access is unavailable.")
    return user_id


@router.websocket("/notifications/live")
async def notification_updates(websocket: WebSocket):
    # Credentials travel in the first frame, never in a logged URL. Durable GET is authoritative.
    await websocket.accept()
    client = None
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), 5)
        if len(raw) > 8192:
            return await websocket.close(code=1008)
        value = json.loads(raw)
        token = value.get("token") if isinstance(value, dict) else None
        if not isinstance(token, str):
            return await websocket.close(code=1008)
        user_id = await run_in_threadpool(socket_user, websocket.app, token)
        client = Redis.from_url(websocket.app.state.settings.redis_url.get_secret_value())
        async with client.pubsub() as messages:
            await messages.subscribe(CHANNEL_PREFIX + str(user_id))
            await websocket.send_json({"event": "notifications.changed"})
            while True:
                await run_in_threadpool(socket_user, websocket.app, token)
                message = await messages.get_message(ignore_subscribe_messages=True, timeout=10)
                await websocket.send_json({"event": "notifications.changed" if message else "ping"})
                await asyncio.sleep(0.05)
    except (
        WebSocketDisconnect,
        HTTPException,
        ValueError,
        TypeError,
        TimeoutError,
        RedisError,
        SQLAlchemyError,
    ):
        try:
            await websocket.close(code=1008)
        except RuntimeError:
            pass
    finally:
        if client:
            await client.aclose()


@router.post("/notifications/{notification_id}/email-retry", status_code=204)
@require_permission(Permission.STANDING_QUERIES_MANAGE)
def retry_email(notification_id: UUID, current: CurrentUser, session: DatabaseSession):
    row = session.scalar(
        visible_notifications(current.user_id)
        .where(Notification.notification_id == notification_id)
        .with_for_update(of=Notification)
    )
    if row is None:
        raise HTTPException(404, "Notification not found or evidence unavailable.")
    if row.email_status != "failed":
        raise HTTPException(409, "Only failed email deliveries can be retried.")
    row.email_status, row.email_attempts, row.email_error = "pending", 0, None
    row.email_next_attempt_at = datetime.now(UTC)
    session.commit()
    return Response(status_code=204)
