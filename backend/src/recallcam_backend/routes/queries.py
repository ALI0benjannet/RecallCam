"""Investigation API: questions (R12), then history, feedback and evidence export (R13).

A question streams newline-delimited JSON events (`contracts.stream`): progress, tool cards,
answer text that R11 has checked sentence by sentence, resets, then exactly one final
outcome. Unchecked model text never leaves the server. If the browser goes away, the run
is cancelled: no further tool or model call starts.
"""

import asyncio
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from enum import StrEnum
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.background import BackgroundTask

from recallcam_backend.dependencies import CurrentUser, DatabaseSession
from recallcam_backend.query.agent import Cancelled
from recallcam_backend.query.authorization import Caller
from recallcam_backend.query.investigation import InvestigationRequest, Investigator, Step
from recallcam_backend.security import require_permission
from recallcam_backend.services import query_history as history
from recallcam_backend.services.evidence_export import build_package, choose_clips
from recallcam_shared.contracts.access import Permission
from recallcam_shared.contracts.answer import Answer, AnswerFailure
from recallcam_shared.contracts.history import (
    ExportInput,
    FeedbackInput,
    QuestionDetail,
    QuestionPage,
)
from recallcam_shared.contracts.query import QueryRejection
from recallcam_shared.contracts.stream import (
    STREAM_EVENT,
    TERMINAL,
    ErrorEvent,
    StreamErrorCode,
    StreamEvent,
)
from recallcam_shared.inference.llm import LLMError, LLMErrorCode
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/queries", tags=["queries"])

UNAVAILABLE = (
    "The question workflow is not initialized. Check backend startup and language-model settings."
)
LLM_UNAVAILABLE = "The language model could not be reached. Try again in a moment."
UNEXPECTED = "The question could not be processed. Try again."
EVIDENCE_DELETED = "A recording used for this answer was just deleted. Ask the question again."
STOPPED = "The question was stopped before the answer was checked."
DISCONNECT_CHECK_SECONDS = 0.5
# Tool arguments are audit details, shown only with audit:read.
HIDDEN = {"tool_calls"}
_exports = BoundedSemaphore(1)  # copying and encoding originals is heavy: one at a time


class InvestigationStatus(BaseModel):
    available: bool
    message: str | None = None


@router.get("/status", response_model=InvestigationStatus)
@require_permission(Permission.QUERIES_CREATE)
def investigation_status(request: Request) -> InvestigationStatus:
    investigator = request.app.state.investigator
    if investigator is None:
        return InvestigationStatus(available=False, message=UNAVAILABLE)
    check = getattr(investigator, "configuration_error", lambda: None)
    message = check()
    return InvestigationStatus(available=message is None, message=message)


@router.post("")
@require_permission(Permission.QUERIES_CREATE)
def ask_question(
    body: InvestigationRequest, request: Request, current: CurrentUser, session: DatabaseSession
) -> StreamingResponse:
    investigator: Investigator | None = request.app.state.investigator
    if investigator is None:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    if message := getattr(investigator, "configuration_error", lambda: None)():
        raise HTTPException(status_code=503, detail=message)
    query_id = history.open_question(session, body, current.user_id)
    caller = Caller(current.user_id, current.role)
    return StreamingResponse(
        _events(investigator, body, caller, request, query_id),
        media_type="application/x-ndjson",
        # Proxies must not hold back or compress the progress lines.
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


async def _events(
    investigator: Investigator,
    body: InvestigationRequest,
    caller: Caller,
    request: Request,
    query_id: UUID,
) -> AsyncIterator[str]:
    """The work runs in a thread; each event is sent as soon as it happens.

    The outcome is logged before it is sent, even if the browser stops listening. A
    browser that goes away cancels the run.
    """
    factory = request.app.state.session_factory
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[dict | None] = asyncio.Queue()
    cancel = Event()

    def put(event: dict | None) -> None:
        try:
            loop.call_soon_threadsafe(events.put_nowait, event)
        except RuntimeError:  # nobody listens any more; the outcome is logged anyway
            pass

    def send(kind: str, fields: dict) -> None:
        put({"type": kind, **fields})

    def report(step: Step, language: str | None = None) -> None:
        send("progress", {"step": step.value, "language": language})

    def work() -> None:
        try:
            result = investigator.run(body, caller, report, query_id, events=send, cancel=cancel)
            history.close_question(factory, query_id, result)  # logged before it is shown
            final = _result_event(result, request)
            send(final.pop("type"), final)
        except Cancelled as stopped:
            close(history.Stopped(STOPPED, stopped.trace))
            send("cancelled", {"message": STOPPED})
        except history.EvidenceDeleted:
            fail(StreamErrorCode.EVIDENCE_DELETED, EVIDENCE_DELETED)
        except LLMError as error:
            logger.warning("Planning failed: %s", error.code.value)
            down = error.code in (
                LLMErrorCode.UNAVAILABLE,
                LLMErrorCode.TIMEOUT,
                LLMErrorCode.RATE_LIMITED,
            )
            message = {
                LLMErrorCode.AUTHENTICATION: (
                    "The language model provider refused the configured credentials."
                ),
                LLMErrorCode.REJECTED: (
                    "The language model provider rejected the request. "
                    "Check the model ID and API compatibility."
                ),
                LLMErrorCode.NOT_CONFIGURED: "The language-model configuration is incomplete.",
                LLMErrorCode.INVALID_RESPONSE: (
                    "The language model returned an invalid structured response. "
                    "Please try again."
                ),
            }.get(error.code, LLM_UNAVAILABLE)
            fail(AnswerFailure.LLM_UNAVAILABLE if down else AnswerFailure.LLM_ERROR, message)
        except Exception:
            logger.exception("Investigation failed")
            fail(StreamErrorCode.INTERNAL_ERROR, UNEXPECTED)
        finally:
            put(None)

    def close(result: history.Stopped | str) -> None:
        try:
            history.close_question(factory, query_id, result)
        except SQLAlchemyError:
            logger.warning("The question could not be updated.")  # it stays RUNNING

    def fail(code: StrEnum, message: str) -> None:
        close(message)
        send("error", {"code": code.value, "message": message})

    Thread(target=work, name="investigation", daemon=True).start()
    sent = 0
    finished = False
    try:
        while True:
            try:
                event = await asyncio.wait_for(events.get(), DISCONNECT_CHECK_SECONDS)
            except TimeoutError:
                if await request.is_disconnected():
                    return
                continue
            if event is None:
                finished = True
                return
            checked = _checked(event, query_id, sent)  # never send an unknown shape
            if checked is not None:
                sent += 1
                yield checked.model_dump_json() + "\n"
    finally:
        if not finished:
            cancel.set()  # stops the agent; the thread still logs the outcome


def _checked(event: dict, query_id: UUID, seq: int) -> StreamEvent | None:
    """A shape outside the stream contract is a bug: drop it, or end with an error."""
    try:
        return STREAM_EVENT.validate_python(event | {"query_id": query_id, "seq": seq})
    except ValidationError:
        logger.exception("A stream event did not match the contract: %s", event.get("type"))
    if event.get("type") not in TERMINAL:
        return None
    fields = {"code": StreamErrorCode.INTERNAL_ERROR, "message": UNEXPECTED}
    return ErrorEvent(query_id=query_id, seq=seq, **fields)


def _result_event(result: Answer | QueryRejection, request: Request) -> dict:
    if isinstance(result, QueryRejection):
        return {"type": "rejection", "rejection": result.model_dump(mode="json")}
    clips = [*result.citations, *result.other_evidence]
    return {
        "type": "answer",
        "answer": result.model_dump(mode="json", exclude=HIDDEN),
        "recordings": _recordings({c.video_id for c in clips}, request),
    }


def _recordings(video_ids: set[UUID], request: Request) -> dict[str, dict]:
    """Names, clocks and thumbnails for the clips. Playback is authorized separately."""
    try:
        with request.app.state.session_factory() as session:
            found, thumbnails = history.describe_recordings(session, video_ids)
    except SQLAlchemyError:
        logger.warning("Cited recordings could not be described.")
        return {}  # the answer stays usable without names
    return _with_thumbnails(found, thumbnails, request)


def _with_thumbnails(found: dict, thumbnails: dict, request: Request) -> dict[str, dict]:
    try:
        store = S3Storage(request.app.state.settings) if thumbnails else None
        for video_id, stored in thumbnails.items():
            found[video_id]["thumbnail_url"] = store.signed_read(*stored)
    except StorageUnavailable:
        logger.warning("Cited recordings have no thumbnail link.")
    return found


# --- History, feedback and export (R13) ---------------------------------------


@router.get("", response_model=QuestionPage)
@require_permission(Permission.QUERIES_CREATE)
def list_questions(
    current: CurrentUser,
    session: DatabaseSession,
    scope: Literal["mine", "everyone"] = "mine",
    search: str = Query(default="", max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> QuestionPage:
    return history.list_questions(
        session,
        current,
        everyone=scope == "everyone",
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get("/{query_id}", response_model=QuestionDetail)
@require_permission(Permission.EVIDENCE_READ)
def read_question(
    query_id: UUID,
    request: Request,
    response: Response,
    current: CurrentUser,
    session: DatabaseSession,
) -> QuestionDetail:
    row = history.visible_question(session, query_id, current)
    clips = history.question_clips(session, query_id)
    outcome = history.stored_outcome(row, clips)
    if outcome and outcome["type"] == "answer":
        found, thumbnails = history.describe_recordings(session, {c.video_id for c in clips})
        outcome["recordings"] = _with_thumbnails(found, thumbnails, request)
    response.headers["Cache-Control"] = "no-store"
    return history.read_question(session, row, current, outcome)


@router.put("/{query_id}/feedback", status_code=204)
@require_permission(Permission.FEEDBACK_CREATE)
def give_feedback(
    query_id: UUID, body: FeedbackInput, current: CurrentUser, session: DatabaseSession
) -> Response:
    row = history.visible_question(session, query_id, current)
    history.set_feedback(session, row, body, current.user_id)
    return Response(status_code=204)


@router.post("/{query_id}/export")
@require_permission(Permission.EVIDENCE_EXPORT)
def export_evidence(
    query_id: UUID,
    body: ExportInput,
    request: Request,
    current: CurrentUser,
    session: DatabaseSession,
) -> FileResponse:
    """A ZIP with the clips cut from the originals and a JSON report."""
    settings = request.app.state.settings
    row = history.visible_question(session, query_id, current)
    clips = choose_clips(session, row, body.clip_ids)
    if not _exports.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another export is running. Try again soon.")
    folder = None
    try:
        scratch = settings.data_dir / "exports"
        scratch.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="evidence-", dir=scratch))
        package = build_package(session, row, clips, current, settings, folder)
        history.log_export(session, row, [clip.clip_id for clip in clips], current.user_id)
    except BaseException as error:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        if isinstance(error, OSError):
            raise HTTPException(
                status_code=507, detail="Export scratch storage is unavailable or full."
            ) from error
        raise
    finally:
        _exports.release()
    return FileResponse(
        package,
        media_type="application/zip",
        filename=f"evidence-{query_id}.zip",
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True),
    )
