"""R13 durable questions: log, history, feedback. No clip is shown before it is logged."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from recallcam_backend.query.investigation import InvestigationRequest
from recallcam_backend.security import Principal
from recallcam_backend.services.audit import record_audit
from recallcam_shared.contracts.access import ROLE_PERMISSIONS, Permission
from recallcam_shared.contracts.answer import Answer, ToolTrace
from recallcam_shared.contracts.history import (
    FeedbackInput,
    QuestionDetail,
    QuestionPage,
    QuestionSummary,
    ToolCallRead,
)
from recallcam_shared.contracts.query import QueryRejection
from recallcam_shared.database.models import (
    Artifact,
    Camera,
    QueryClip,
    QueryFeedback,
    QueryLog,
    QueryToolCall,
    User,
    Video,
)

ANSWERED_STATUSES = {"ANSWERED", "NOT_FOUND", "EVIDENCE_ONLY", "FAILED"}


class EvidenceDeleted(Exception):
    """A returned recording was deleted while the question was running."""


# --- Writing ----------------------------------------------------------------


def open_question(session: Session, request: InvestigationRequest, user_id: UUID) -> UUID:
    """Commit the question before any search, so that a crash still leaves a trace."""
    row = QueryLog(
        user_id=user_id,
        asked_at=datetime.now(UTC),
        purpose=request.purpose,
        question=request.question,
        limits=request.model_dump(mode="json", include={"camera_ids", "t_start_abs", "t_end_abs"}),
    )
    session.add(row)
    session.commit()
    return row.query_id


@dataclass(frozen=True)
class Stopped:
    """A question stopped by its user. Only the tool calls that ran are kept, no draft text."""

    message: str
    tool_calls: list[ToolTrace]


def close_question(
    factory: sessionmaker, query_id: UUID, result: Answer | QueryRejection | Stopped | str
) -> None:
    """Save the checked outcome. A string is an error message."""
    with factory() as session:
        row = session.get(QueryLog, query_id, with_for_update=True)
        row.finished_at = datetime.now(UTC)
        if isinstance(result, str):
            row.status, row.text = "ERROR", result
        elif isinstance(result, Stopped):
            row.status, row.text = "CANCELLED", result.message
            _save_tool_calls(session, row, result.tool_calls)
        elif isinstance(result, QueryRejection):
            row.status, row.text = "REJECTED", result.message
            row.rejection_code = result.code.value
        else:
            _save_answer(session, row, result)
        session.commit()


def _save_answer(session: Session, row: QueryLog, answer: Answer) -> None:
    clips = [*answer.citations, *answer.other_evidence]
    videos = {clip.video_id for clip in clips}
    # The shared lock waits for a deletion in progress, which then erases or hides the footage.
    available = set(
        session.scalars(
            select(Video.video_id)
            .where(Video.video_id.in_(videos), Video.upload_state == "ready")
            .order_by(Video.video_id)
            .with_for_update(read=True)
        )
    )
    if available != videos:
        raise EvidenceDeleted
    row.status = answer.status.value
    row.text = answer.text
    row.producer_version = answer.producer_version
    row.plan = answer.plan.model_dump(mode="json")
    row.confidence = answer.confidence
    row.answer_count = answer.count
    row.failure = answer.failure.value if answer.failure else None
    row.model = answer.model
    row.prompt_version = answer.prompt_version
    row.latency_ms = answer.latency_ms
    cited = {clip.id for clip in answer.citations}
    for position, clip in enumerate(clips):
        session.add(
            QueryClip(
                query_id=row.query_id,
                clip_id=clip.id,
                position=position,
                cited=clip.id in cited,
                video_id=clip.video_id,
                camera_id=clip.clip.camera_id,
                index_revision_id=clip.index_revision_id,
                t_start=clip.t_start,
                t_end=clip.t_end,
                t_start_abs=clip.t_start_abs,
                t_end_abs=clip.t_end_abs,
                record=clip.model_dump(mode="json"),
            )
        )
    _save_tool_calls(session, row, answer.tool_calls)


def _save_tool_calls(session: Session, row: QueryLog, calls: list[ToolTrace]) -> None:
    for position, call in enumerate(calls):
        session.add(
            QueryToolCall(
                query_id=row.query_id,
                position=position,
                name=call.name[:80],
                arguments=call.arguments,
                outcome=call.outcome.value,
                evidence_ids=call.evidence_ids,
                count=call.count,
                latency_ms=call.latency_ms,
            )
        )


def set_feedback(session: Session, row: QueryLog, body: FeedbackInput, user_id: UUID) -> None:
    if row.status not in ANSWERED_STATUSES:
        raise HTTPException(status_code=409, detail="This question has no answer to review.")
    if body.target != "answer" and session.get(QueryClip, (row.query_id, body.target)) is None:
        raise HTTPException(status_code=404, detail="Clip not found for this question.")
    key = {"query_id": row.query_id, "target": body.target, "user_id": user_id}
    if body.verdict is None:
        session.execute(delete(QueryFeedback).filter_by(**key))
    else:
        session.execute(
            insert(QueryFeedback)
            .values(**key, verdict=body.verdict)
            .on_conflict_do_update(
                index_elements=list(key),
                set_={"verdict": body.verdict, "updated_at": func.now()},
            )
        )
    session.commit()


def log_export(session: Session, row: QueryLog, clip_ids: list[str], user_id: UUID) -> None:
    record_audit(
        session,
        actor_id=user_id,
        action="query.evidence_exported",
        resource_type="query",
        resource_id=row.query_id,
        details={"clip_ids": clip_ids},
    )
    session.commit()


# --- Reading ----------------------------------------------------------------


def can_audit(current: Principal) -> bool:
    return Permission.AUDIT_READ in ROLE_PERMISSIONS[current.role]


def visible_question(session: Session, query_id: UUID, current: Principal) -> QueryLog:
    """Own questions, or every question with audit:read. Others look like missing ones."""
    row = session.get(QueryLog, query_id)
    if row is None or (row.user_id != current.user_id and not can_audit(current)):
        raise HTTPException(status_code=404, detail="Question not found.")
    return row


def _summaries():
    clips = (
        select(func.count())
        .where(QueryClip.query_id == QueryLog.query_id)
        .correlate(QueryLog)
        .scalar_subquery()
    )
    return select(QueryLog, User.display_name, clips).outerjoin(
        User, User.user_id == QueryLog.user_id
    )


def _summary(row: QueryLog, user_name: str | None, clip_count: int) -> QuestionSummary:
    return QuestionSummary(
        query_id=row.query_id,
        asked_at=row.asked_at,
        user_name=user_name or "Former account",
        purpose=row.purpose,
        question=row.question,
        status=row.status,
        clip_count=clip_count,
        evidence_removed=row.evidence_removed_at is not None,
    )


def list_questions(
    session: Session, current: Principal, *, everyone: bool, search: str, page: int, page_size: int
) -> QuestionPage:
    if everyone and not can_audit(current):
        raise HTTPException(
            status_code=403, detail="Your role does not have permission to audit questions."
        )
    query = _summaries()
    if not everyone:
        query = query.where(QueryLog.user_id == current.user_id)
    if search.strip():
        term = search.strip()
        matches = [
            QueryLog.question.icontains(term, autoescape=True),
            QueryLog.purpose.icontains(term, autoescape=True),
        ]
        if everyone:
            matches.append(User.display_name.icontains(term, autoescape=True))
        query = query.where(or_(*matches))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(
        query.order_by(QueryLog.asked_at.desc(), QueryLog.query_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return QuestionPage(
        items=[_summary(*row) for row in rows], total=total, page=page, page_size=page_size
    )


def question_clips(session: Session, query_id: UUID) -> list[QueryClip]:
    return list(
        session.scalars(
            select(QueryClip).where(QueryClip.query_id == query_id).order_by(QueryClip.position)
        )
    )


def read_question(
    session: Session, row: QueryLog, current: Principal, outcome: dict | None
) -> QuestionDetail:
    summary = _summary(
        *session.execute(_summaries().where(QueryLog.query_id == row.query_id)).one()
    )
    feedback = session.execute(
        select(QueryFeedback.target, QueryFeedback.verdict).where(
            QueryFeedback.query_id == row.query_id, QueryFeedback.user_id == current.user_id
        )
    )
    calls = None
    if can_audit(current):
        calls = [
            ToolCallRead.model_validate(call)
            for call in session.scalars(
                select(QueryToolCall)
                .where(QueryToolCall.query_id == row.query_id)
                .order_by(QueryToolCall.position)
            )
        ]
    return QuestionDetail(
        **summary.model_dump(),
        outcome=outcome,
        feedback=dict(feedback.all()),
        tool_calls=calls,
    )


def stored_outcome(row: QueryLog, clips: list[QueryClip]) -> dict | None:
    """The final stream event, without `recordings`. Deleted footage leaves only its times."""
    if row.status == "RUNNING":
        return None
    if row.status == "REJECTED":
        return {
            "type": "rejection",
            "rejection": {"code": row.rejection_code, "message": row.text, "retryable": False},
        }
    if row.status == "ERROR":
        return {"type": "error", "message": row.text}
    if row.status == "CANCELLED":
        return {"type": "cancelled", "message": row.text}
    records = [(clip.cited, clip.record or _bare_clip(clip)) for clip in clips]
    return {
        "type": "answer",
        "answer": {
            "producer_version": row.producer_version,
            "query_id": str(row.query_id),
            "status": row.status,
            "text": row.text or "",
            "plan": row.plan,
            "citations": [record for cited, record in records if cited],
            "other_evidence": [record for cited, record in records if not cited],
            "confidence": row.confidence,
            "count": row.answer_count,
            "failure": row.failure,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "latency_ms": row.latency_ms,
        },
    }


def _bare_clip(clip: QueryClip) -> dict:
    return {
        "id": clip.clip_id,
        "video_id": str(clip.video_id),
        "index_revision_id": str(clip.index_revision_id),
        "t_start": clip.t_start,
        "t_end": clip.t_end,
        "t_start_abs": clip.t_start_abs.isoformat(),
        "t_end_abs": clip.t_end_abs.isoformat(),
        "clip": {"camera_id": str(clip.camera_id)},
        "verified": None,
        "caption": None,
    }


def describe_recordings(session: Session, video_ids: set[UUID]) -> tuple[dict, dict]:
    """Names and clocks of the stored recordings, and their thumbnail objects."""
    if not video_ids:
        return {}, {}
    rows = session.execute(
        select(Video, Camera)
        .join(Camera)
        .where(Video.video_id.in_(video_ids), Video.upload_state == "ready")
    ).all()
    found = {
        str(video.video_id): {
            "title": video.title,
            "camera_name": camera.name,
            "timezone": video.recording_timezone,
            "thumbnail_url": None,
        }
        for video, camera in rows
    }
    thumbnails = {
        str(item.video_id): (item.bucket, item.object_key, item.content_type)
        for item in session.scalars(
            select(Artifact).where(Artifact.video_id.in_(video_ids), Artifact.kind == "thumbnail")
        )
        if str(item.video_id) in found
    }
    return found, thumbnails
