"""Investigation API (R12). A question streams its progress, then one checked result.

The stream is newline-delimited JSON. Draft answer text is never sent: R11 checks the text
only once it is complete, so an unchecked sentence could otherwise reach the screen.
"""

import json
import logging
from collections.abc import Iterator
from queue import Queue
from threading import Thread
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from recallcam_backend.dependencies import CurrentUser
from recallcam_backend.query.authorization import Caller
from recallcam_backend.query.investigation import InvestigationRequest, Investigator, Step
from recallcam_backend.security import require_permission
from recallcam_shared.contracts.access import Permission
from recallcam_shared.contracts.answer import Answer
from recallcam_shared.contracts.query import QueryRejection
from recallcam_shared.database.models import Artifact, Camera, Video
from recallcam_shared.inference.llm import LLMError
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/queries", tags=["queries"])

UNAVAILABLE = (
    "Questions are unavailable: no validated index is published yet. "
    "Recordings can still be viewed in the library."
)
LLM_UNAVAILABLE = "The language model could not be reached. Try again in a moment."
UNEXPECTED = "The question could not be processed. Try again."
# Audit details such as tool arguments stay on the server (R13).
HIDDEN = {"tool_calls"}


class InvestigationStatus(BaseModel):
    available: bool
    message: str | None = None


@router.get("/status", response_model=InvestigationStatus)
@require_permission(Permission.QUERIES_CREATE)
def investigation_status(request: Request) -> InvestigationStatus:
    available = request.app.state.investigator is not None
    return InvestigationStatus(available=available, message=None if available else UNAVAILABLE)


@router.post("")
@require_permission(Permission.QUERIES_CREATE)
def ask_question(
    body: InvestigationRequest, request: Request, current: CurrentUser
) -> StreamingResponse:
    investigator: Investigator | None = request.app.state.investigator
    if investigator is None:
        raise HTTPException(status_code=501, detail=UNAVAILABLE)
    caller = Caller(current.user_id, current.role)
    return StreamingResponse(
        _events(investigator, body, caller, request),
        media_type="application/x-ndjson",
        # Proxies must not hold back or compress the progress lines.
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


def _events(
    investigator: Investigator, body: InvestigationRequest, caller: Caller, request: Request
) -> Iterator[str]:
    """The work runs in a thread, so each step is sent when it starts."""
    events: Queue[dict | None] = Queue()

    def report(step: Step) -> None:
        events.put({"type": "progress", "step": step.value})

    def work() -> None:
        try:
            result = investigator.run(body, caller, report)
            events.put(_result_event(result, request))
        except LLMError as error:
            logger.warning("Planning failed: %s", error.code.value)
            events.put({"type": "error", "message": LLM_UNAVAILABLE})
        except Exception:
            logger.exception("Investigation failed")
            events.put({"type": "error", "message": UNEXPECTED})
        finally:
            events.put(None)

    Thread(target=work, name="investigation", daemon=True).start()
    while (event := events.get()) is not None:
        yield json.dumps(event, ensure_ascii=False) + "\n"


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
    if not video_ids:
        return {}
    try:
        with request.app.state.session_factory() as session:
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
                    select(Artifact).where(
                        Artifact.video_id.in_(video_ids), Artifact.kind == "thumbnail"
                    )
                )
            }
    except SQLAlchemyError:
        logger.warning("Cited recordings could not be described.")
        return {}  # the answer stays usable without names
    try:
        store = S3Storage(request.app.state.settings) if thumbnails else None
        for video_id in found.keys() & thumbnails.keys():
            found[video_id]["thumbnail_url"] = store.signed_read(*thumbnails[video_id])
    except StorageUnavailable:
        logger.warning("Cited recordings have no thumbnail link.")
    return found
