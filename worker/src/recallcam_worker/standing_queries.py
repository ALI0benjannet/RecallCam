"""R14 worker-only publication scanning, evaluation and durable email delivery."""

import hashlib
import json
import logging
import smtplib
import ssl
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from threading import Event
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from recallcam_backend.query.authorization import Caller, build_scope
from recallcam_backend.query.catalogue import PostgresCatalogue
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.retrieval.matching import subject_matches
from recallcam_backend.query.retrieval.models import SearchScope
from recallcam_backend.query.runtime import configured_search
from recallcam_backend.query.tools.stores import PostgresCaptions
from recallcam_shared.contracts.access import ROLE_PERMISSIONS, Permission, Role
from recallcam_shared.contracts.perception import Event as VideoEvent
from recallcam_shared.contracts.perception import Track
from recallcam_shared.contracts.query import QueryPlan, QueryTimeRange
from recallcam_shared.database.models import (
    AuditEvent,
    CaptionOutputRecord,
    EventRecord,
    IndexRevision,
    Notification,
    PublishedIndex,
    TrackRecord,
    User,
    Video,
    WatchEvaluation,
    WatchRule,
)
from recallcam_shared.inference.llm import HttpLLMClient
from recallcam_shared.media_queue import redis_connection
from recallcam_shared.standing_queries import CHANNEL_PREFIX, RuleInput, eligible_windows

logger = logging.getLogger(__name__)
EXECUTION_LOCK = 76421931
PROMPT_VERSION = "standing_query.v1"
MAX_EVENT_MATCHES = 500


def permitted(user):
    return bool(
        user
        and user.is_active
        and Permission.STANDING_QUERIES_MANAGE in ROLE_PERMISSIONS[Role(user.role)]
    )


def notify(settings, user_id):
    try:
        with redis_connection(settings) as client:
            client.publish(CHANNEL_PREFIX + str(user_id), "changed")
    except RedisError:
        pass  # Stored notifications remain available through GET and UI reconciliation.


def evidence(video, start, end, *, text, key, chunks, **extra):
    begin, finish = max(video.recording_start, start), min(video.recording_end, end)
    if begin >= finish:
        return None
    return {
        "match_key": hashlib.sha256(f"{video.video_id}:{key}".encode()).hexdigest(),
        "text": text,
        "t_start": (begin - video.recording_start).total_seconds(),
        "t_end": (finish - video.recording_start).total_seconds(),
        "t_start_abs": begin.isoformat(),
        "t_end_abs": finish.isoformat(),
        "camera_id": str(video.camera_id),
        "chunk_ids": list(chunks),
        "producer_version": "r14-watch/1.0",
        **extra,
    }


def event_matches(factory, rule, config, video, revision_id, windows):
    matches = []
    with factory() as session:
        for begin, end in windows:
            statement = (
                select(EventRecord.record, TrackRecord.record)
                .outerjoin(
                    TrackRecord,
                    and_(
                        TrackRecord.video_id == EventRecord.video_id,
                        TrackRecord.index_revision_id == EventRecord.index_revision_id,
                        TrackRecord.track_id == EventRecord.track_id,
                    ),
                )
                .where(
                    EventRecord.index_revision_id == revision_id,
                    EventRecord.video_id == video.video_id,
                    EventRecord.camera_id == rule.camera_id,
                    EventRecord.event_type == config.event_type.value,
                    EventRecord.t_abs < end,
                    or_(
                        EventRecord.t_end_abs > begin,
                        and_(EventRecord.t_end_abs.is_(None), EventRecord.t_abs >= begin),
                    ),
                )
            )
            if config.line_id:
                statement = statement.where(EventRecord.line_id == config.line_id)
            if config.zone_id:
                statement = statement.where(EventRecord.zone_id == config.zone_id)
            rows = session.execute(
                statement.order_by(EventRecord.t_abs, EventRecord.event_id).limit(
                    MAX_EVENT_MATCHES + 1
                )
            ).all()
            if len(rows) > MAX_EVENT_MATCHES:
                raise ValueError("Too many matching events. Narrow the rule's schedule.")
            for record, track_record in rows:
                event = VideoEvent.model_validate(record)
                if event.confidence < config.min_confidence:
                    continue
                if config.subject and (
                    not track_record
                    or not subject_matches(config.subject, Track.model_validate(track_record))
                ):
                    continue
                if (
                    config.min_duration_seconds
                    and (min(event.t_end_abs, end) - max(event.t_abs, begin)).total_seconds()
                    < config.min_duration_seconds
                ):
                    continue
                match = evidence(
                    video,
                    max(begin, event.t_abs - timedelta(seconds=5)),
                    min(end, (event.t_end_abs or event.t_abs) + timedelta(seconds=5)),
                    text=f"{event.event_type.value}: saved conditions matched.",
                    key=f"{event.event_type}:{event.track_id}:{event.t_abs.isoformat()}:{begin.isoformat()}",
                    chunks=event.chunk_ids,
                    event_id=str(event.event_id),
                    confidence=event.confidence,
                )
                if match:
                    matches.append(match)
    return matches


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_id: UUID
    confidence: float = Field(ge=0, le=1)
    quote: str = Field(min_length=1, max_length=2000)


class Decisions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matches: list[Decision] = Field(max_length=8)


def bounded_captions(factory, candidate, begin, end):
    # A caption spanning outside the schedule cannot prove an action happened inside it.
    with factory() as session:
        ids = list(
            session.scalars(
                select(CaptionOutputRecord.chunk_id).where(
                    CaptionOutputRecord.index_revision_id == candidate.index_revision_id,
                    CaptionOutputRecord.video_id == candidate.video_id,
                    CaptionOutputRecord.chunk_id.in_(candidate.clip.chunk_ids),
                    CaptionOutputRecord.t_start_abs >= max(begin, candidate.t_start_abs),
                    CaptionOutputRecord.t_end_abs <= min(end, candidate.t_end_abs),
                )
            )
        )
    return PostgresCaptions(factory).captions(candidate.index_revision_id, ids)


def semantic_matches(factory, settings, rule, config, video, revision_id, windows):
    # Reuse R02/R03/R04/R05 interfaces. No weights or unbounded agent loop in this worker.
    matches = []
    with ExitStack() as resources:
        effective = settings.model_copy(
            update={"llm_timeout_seconds": min(30, settings.llm_timeout_seconds)}
        )
        llm = resources.enter_context(HttpLLMClient(effective))
        search = configured_search(resources, factory, effective)
        ranker = Ranker(search, top_k=8, max_variants=1)
        with factory() as session:
            user = session.get(User, rule.user_id)
            if not permitted(user):
                raise ValueError("Rule owner is unavailable.")
            caller = Caller(rule.user_id, Role(user.role))
        for begin, end in windows:
            plan = QueryPlan.model_validate(rule.plan).model_copy(
                update={
                    "time_range": QueryTimeRange(
                        t_start_abs=begin, t_end_abs=end, timezone=rule.timezone
                    )
                }
            )
            catalogue = PostgresCatalogue(factory)()
            base = build_scope(caller, plan, catalogue)
            scope = SearchScope(
                base.camera_ids, frozenset({revision_id}) & base.revision_ids, begin, end
            )
            report = ranker.rank(uuid4(), plan, scope, catalogue)
            candidates = report.results.candidates
            if not candidates:
                if report.skipped and len(report.skipped) >= 4:
                    raise ValueError("Search services are unavailable.")
                continue
            sources = {}
            for candidate in candidates:
                rows = bounded_captions(factory, candidate, begin, end)
                content = "\n".join(rows.values())[:6000]
                if content:
                    sources[str(candidate.candidate_id)] = content
            if not sources:
                raise ValueError("The retrieved candidates have no captions for rule verification.")
            prompt = (settings.standing_query_prompt_path).read_text()
            raw = llm.complete_json(
                system=prompt,
                user=json.dumps(
                    {"condition": config.description, "candidates": sources}, ensure_ascii=False
                ),
                json_schema=Decisions.model_json_schema(),
            )
            decisions = Decisions.model_validate_json(raw)
            known = {str(c.candidate_id): c for c in candidates}
            seen = set()
            for decision in decisions.matches:
                key = str(decision.candidate_id)
                if key in seen or key not in sources or decision.quote not in sources[key]:
                    raise ValueError("Rule verification returned unsupported evidence.")
                seen.add(key)
                if decision.confidence < config.min_confidence:
                    continue
                c = known[key]
                match = evidence(
                    video,
                    c.t_start_abs,
                    c.t_end_abs,
                    text=decision.quote,
                    key=f"semantic:{c.t_start:.3f}:{c.t_end:.3f}",
                    chunks=c.clip.chunk_ids,
                    confidence=decision.confidence,
                    prompt_version=PROMPT_VERSION,
                )
                if match:
                    matches.append(match)
    return matches


def discover(factory):
    """The published catalogue is the durable source; Redis delivery loss cannot lose work."""
    with factory() as session:
        done = (
            select(WatchEvaluation.rule_id)
            .where(
                WatchEvaluation.rule_id == WatchRule.rule_id,
                WatchEvaluation.rule_version == WatchRule.version,
                WatchEvaluation.index_revision_id == IndexRevision.index_revision_id,
            )
            .exists()
        )
        pairs = session.execute(
            select(WatchRule.rule_id, WatchRule.version, IndexRevision.index_revision_id)
            .join(IndexRevision, IndexRevision.camera_id == WatchRule.camera_id)
            .join(
                PublishedIndex, PublishedIndex.index_revision_id == IndexRevision.index_revision_id
            )
            .join(Video, Video.video_id == IndexRevision.video_id)
            .join(User, User.user_id == WatchRule.user_id)
            .where(
                WatchRule.enabled.is_(True),
                User.is_active.is_(True),
                User.role.in_(("supervisor", "administrator")),
                IndexRevision.state == "published",
                IndexRevision.published_at >= WatchRule.created_at,
                Video.upload_state == "ready",
                Video.metadata_state == "ready",
                ~done,
            )
            .order_by(IndexRevision.published_at, WatchRule.rule_id)
            .limit(100)
        ).all()
        for rule_id, version, revision_id in pairs:
            session.execute(
                insert(WatchEvaluation)
                .values(rule_id=rule_id, rule_version=version, index_revision_id=revision_id)
                .on_conflict_do_nothing()
            )
        session.commit()


def evaluate_one(factory, settings, *, evaluator=None):
    now = datetime.now(UTC)
    with factory() as session:
        item = session.scalar(
            select(WatchEvaluation)
            .where(
                WatchEvaluation.status.in_(("pending", "running", "failed")),
                WatchEvaluation.next_attempt_at <= now,
                WatchEvaluation.attempts < 5,
            )
            .order_by(WatchEvaluation.next_attempt_at, WatchEvaluation.rule_id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if item is None:
            return False
        key = (item.rule_id, item.rule_version, item.index_revision_id)
        rule, revision = session.get(WatchRule, item.rule_id), session.get(
            IndexRevision, item.index_revision_id
        )
        video = session.get(Video, revision.video_id) if revision else None
        pointer = session.get(PublishedIndex, video.video_id) if video else None
        if (
            not rule
            or not revision
            or not video
            or not pointer
            or pointer.index_revision_id != item.index_revision_id
            or video.upload_state != "ready"
            or not rule.enabled
            or rule.version != item.rule_version
            or not permitted(session.get(User, rule.user_id))
        ):
            item.status, item.finished_at = "skipped", now
            session.commit()
            return True
        config = RuleInput.model_validate(rule.configuration)
        windows = eligible_windows(rule, config, video.recording_start, video.recording_end)
        if not windows:
            item.status, item.finished_at = "skipped", now
            session.commit()
            return True
        item.status, item.attempts = "running", item.attempts + 1
        item.next_attempt_at = now + timedelta(minutes=10)
        session.commit()
    try:
        if evaluator:
            matches = evaluator(factory, settings, rule, config, video, key[2], windows)
        elif config.kind == "event":
            matches = event_matches(factory, rule, config, video, key[2], windows)
        else:
            matches = semantic_matches(factory, settings, rule, config, video, key[2], windows)
        with factory() as session:
            current = session.get(WatchRule, key[0], with_for_update=True)
            source = session.get(Video, video.video_id, with_for_update=True)
            pointer = session.get(PublishedIndex, video.video_id)
            item = session.get(WatchEvaluation, key, with_for_update=True)
            if not item:
                return True
            if (
                not current
                or current.version != key[1]
                or not current.enabled
                or not permitted(session.get(User, current.user_id))
                or not source
                or source.upload_state != "ready"
                or not pointer
                or pointer.index_revision_id != key[2]
            ):
                item.status, item.finished_at = "skipped", datetime.now(UTC)
                session.commit()
                return True
            for match in matches:
                match = dict(match)
                match_key = match.pop("match_key")
                match["rule_name"] = current.name
                session.execute(
                    insert(Notification)
                    .values(
                        notification_id=uuid4(),
                        user_id=current.user_id,
                        rule_id=current.rule_id,
                        rule_version=current.version,
                        video_id=video.video_id,
                        index_revision_id=key[2],
                        match_key=match_key,
                        evidence=match,
                        email_status="pending" if config.email_enabled else "disabled",
                    )
                    .on_conflict_do_update(
                        constraint="uq_notifications_rule_match",
                        set_={"index_revision_id": key[2], "evidence": match},
                    )
                )
            item.status, item.finished_at, item.last_error, item.matches = (
                "completed",
                datetime.now(UTC),
                None,
                len(matches),
            )
            session.add(
                AuditEvent(
                    actor_id=current.user_id,
                    action="watch_rule.evaluated",
                    resource_type="watch_rule",
                    resource_id=str(current.rule_id),
                    details={
                        "index_revision_id": str(key[2]),
                        "matches": len(matches),
                        "purpose": config.purpose,
                    },
                )
            )
            session.commit()
        if matches:
            notify(settings, rule.user_id)
    except Exception as error:
        with factory() as session:
            item = session.get(WatchEvaluation, key)
            if item:
                item.status = "failed"
                item.last_error = (
                    "Evaluation failed. Check the configured search/model services, then retry."
                )
                item.next_attempt_at = datetime.now(UTC) + timedelta(
                    seconds=min(900, 30 * 2**item.attempts)
                )
                session.commit()
        logger.warning("Watch evaluation deferred (%s).", type(error).__name__)
    return True


def send_email(settings, recipient, notification_id):
    if (
        not settings.smtp_host
        or not settings.smtp_from_email
        or not settings.smtp_username
        or not settings.smtp_password.get_secret_value()
    ):
        raise ValueError("SMTP is not configured.")
    message = EmailMessage()
    message["From"], message["To"] = str(settings.smtp_from_email), recipient
    message["Subject"] = "RecallCam: new watch-rule evidence"
    message["Message-ID"] = (
        f"<recallcam-{notification_id}@{str(settings.smtp_from_email).split('@')[-1]}>"
    )
    message.set_content(
        "A saved watch rule has matching evidence. Sign in to RecallCam to review it.\n\n"
        + str(settings.app_public_url).rstrip("/")
        + "/notifications\n\nThis email contains no footage or expiring playback links."
    )
    context = ssl.create_default_context()
    if settings.smtp_security == "ssl":
        server = smtplib.SMTP_SSL(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.smtp_timeout_seconds,
            context=context,
        )
    else:
        server = smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds
        )
    with server:
        if settings.smtp_security == "starttls":
            server.starttls(context=context)
        server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        server.send_message(message)


def deliver_emails(factory, settings, *, sender=send_email):
    if not settings.smtp_enabled:
        return
    with factory() as session:
        rows = list(
            session.scalars(
                select(Notification)
                .where(
                    Notification.email_status.in_(("pending", "failed")),
                    Notification.email_attempts < 8,
                    Notification.email_next_attempt_at <= func.now(),
                )
                .order_by(Notification.created_at)
                .limit(10)
                .with_for_update(skip_locked=True)
            )
        )
        for row in rows:
            user, rule = session.get(User, row.user_id), session.get(WatchRule, row.rule_id)
            source, pointer = session.get(Video, row.video_id), session.get(
                PublishedIndex, row.video_id
            )
            if (
                not permitted(user)
                or not rule
                or not rule.enabled
                or rule.version != row.rule_version
                or not rule.configuration.get("email_enabled")
                or not source
                or source.upload_state != "ready"
                or not pointer
                or pointer.index_revision_id != row.index_revision_id
            ):
                row.email_status, row.email_error = "disabled", None
                continue
            row.email_attempts += 1
            try:
                sender(settings, user.email, row.notification_id)
                row.email_status, row.email_error = "sent", None
            except Exception as error:
                row.email_status = "failed"
                row.email_error = (
                    "Email delivery failed. Check SMTP configuration; delivery will retry."
                )
                row.email_next_attempt_at = datetime.now(UTC) + timedelta(
                    seconds=min(3600, 30 * 2**row.email_attempts)
                )
                logger.warning("Notification email deferred (%s).", type(error).__name__)
        session.commit()


def sweep(factory, settings):
    if not settings.standing_queries_enabled:
        return
    with factory.kw["bind"].connect() as connection:
        locked = connection.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": EXECUTION_LOCK}
        )
        connection.commit()
        if not locked:
            return
        try:
            discover(factory)
            evaluate_one(factory, settings)
            deliver_emails(factory, settings)
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": EXECUTION_LOCK})
            connection.commit()


def run_standing_queries(factory, settings, stopped: Event):
    while not stopped.is_set():
        try:
            sweep(factory, settings)
        except (SQLAlchemyError, OSError, ValueError):
            logger.warning("Standing-query maintenance unavailable; durable work will retry.")
        stopped.wait(settings.standing_query_interval_seconds)
