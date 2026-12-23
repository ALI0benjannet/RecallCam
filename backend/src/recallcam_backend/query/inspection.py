"""R10 inspection of supplied candidate frames, connected by query.runtime."""

import json
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from recallcam_backend.query.planner import find_sensitive
from recallcam_backend.query.tools.base import ToolError
from recallcam_backend.query.tools.ports import Observation
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.preparation import FrameReference
from recallcam_shared.inference.vlm import HttpVLMClient, VLMError, VLMImage

PROMPT_VERSION = "inspect.v3"
PRODUCER_VERSION = "r10-inspection/1.2"
PROMPT_PATH = Path(__file__).resolve().parents[4] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"


@dataclass(frozen=True)
class InspectionFrame:
    reference: FrameReference
    image: VLMImage


class ClipFrameSource(Protocol):
    """Trusted application adapter, never a model-supplied URL or filesystem path.

    Load only this candidate's footage from private storage, within the deadline and
    frame/byte limits. Normalize storage/decoding failures to ToolError. The caller
    must have authorized the candidate before invoking inspection.
    """

    def frames(
        self, clip: EvidenceItem, *, max_frames: int, timeout: float
    ) -> Sequence[InspectionFrame]: ...


@dataclass(frozen=True)
class InspectionResult(Observation):
    """R09-compatible observation with application-owned provenance for future R13 audit."""

    claim_kind: Literal["static", "temporal"]
    model: str
    prompt_version: str
    producer_version: str
    frames: tuple[FrameReference, ...]
    supporting_frames: tuple[FrameReference, ...]
    elapsed_seconds: float


class _Response(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: str = Field(min_length=1, max_length=2000)
    claim_kind: Literal["static", "temporal"]
    supports_question: StrictBool | None
    supporting_frames: list[StrictInt] = Field(max_length=64)


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


class VLMClipInspector:
    """Implements the existing ClipInspector port without changing shared contracts.

    R04/R09 retain authorization and publication checks before and after this call.
    This component neither searches an archive nor decides who may inspect footage.
    The owner closes the HTTP client, which can be reused across inspections.
    """

    def __init__(
        self,
        client: HttpVLMClient,
        frames: ClipFrameSource,
        *,
        max_frames: int = 8,
        max_clip_seconds: float = 150,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
            raise ValueError("max_frames must be a positive integer.")
        if (
            isinstance(max_clip_seconds, bool)
            or not isinstance(max_clip_seconds, (int, float))
            or not math.isfinite(max_clip_seconds)
            or max_clip_seconds <= 0
            or max_clip_seconds > 150
        ):
            raise ValueError("max_clip_seconds must be positive and at most 150.")
        self.client, self.source, self.clock = client, frames, clock
        self.max_frames = min(max_frames, client.max_frames)
        self.max_clip_seconds = max_clip_seconds

    def inspect(
        self, clip: EvidenceItem, *, user_question: str, focus: str, timeout: float
    ) -> InspectionResult:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (float, int))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ToolError("Clip inspection needs a positive finite time budget.")
        start = self.clock()
        deadline = start + timeout

        def remaining() -> float:
            left = deadline - self.clock()
            if left <= 0:
                raise ToolError("The clip inspection time budget expired.")
            return left

        try:
            # Revalidate even model_copy/model_construct inputs; accept Citation subclasses.
            clip = EvidenceItem.model_validate(clip.model_dump(exclude={"id"}))
        except (ValidationError, AttributeError):
            raise ToolError("Clip inspection received invalid evidence.") from None
        if clip.t_end - clip.t_start > self.max_clip_seconds:
            raise ToolError("This clip is too long to inspect. Search for a shorter one.")
        for text in (user_question, focus):
            if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                raise ToolError("Supply a bounded question and inspection focus.")
            if find_sensitive(text):
                raise ToolError("Clip inspection refused a sensitive-attribute question.")

        frames = self.source.frames(clip, max_frames=self.max_frames, timeout=remaining())
        remaining()
        frames = self._validate_frames(clip, frames)
        context = {
            "user_question": user_question,
            "focus": focus,
            "frames": [
                {"image": i + 1, "offset_seconds": f.reference.t - clip.t_start}
                for i, f in enumerate(frames)
            ],
        }
        try:
            reply = self.client.describe(
                system=system_prompt(),
                prompt=json.dumps(context, ensure_ascii=False),
                images=[f.image for f in frames],
                timeout_seconds=remaining(),
            )
        except VLMError as error:
            raise ToolError(f"Clip inspection failed ({error.code.value}).") from None
        remaining()
        if reply.model != self.client.model:
            raise ToolError("The inspection model did not match the configured model.")
        try:
            body = _Response.model_validate_json(reply.text)
            indices = body.supporting_frames
            if (
                not body.text.strip()
                or len(indices) != len(set(indices))
                or any(i < 1 or i > len(frames) for i in indices)
                or (body.supports_question is not None and not indices)
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise ToolError("The VLM returned an invalid inspection observation.") from None
        if find_sensitive(body.text):
            raise ToolError("The observation was withheld by the sensitive-attribute filter.")
        decision = body.supports_question
        if body.claim_kind == "temporal" and decision is not None:
            # A temporal decision needs a visible comparison, not inference from absence
            # or a single sampled view. Keep the factual observation as an abstention.
            if len(frames) < 2 or len(indices) < 2:
                decision = None
        return InspectionResult(
            text=body.text.strip(),
            supports_question=decision,
            claim_kind=body.claim_kind,
            model=reply.model,
            prompt_version=PROMPT_VERSION,
            producer_version=PRODUCER_VERSION,
            frames=tuple(f.reference for f in frames),
            supporting_frames=tuple(frames[i - 1].reference for i in indices),
            elapsed_seconds=self.clock() - start,
        )

    def _validate_frames(
        self, clip: EvidenceItem, supplied: Sequence[InspectionFrame]
    ) -> list[InspectionFrame]:
        if not 1 <= len(supplied) <= self.max_frames:
            raise ToolError("Clip inspection needs a bounded, nonempty frame selection.")
        result = []
        origin = clip.t_start_abs.timestamp() - clip.t_start
        try:
            for item in supplied:
                ref = FrameReference.model_validate(item.reference.model_dump())
                if (
                    (ref.video_id, ref.camera_id, ref.index_revision_id)
                    != (clip.video_id, clip.clip.camera_id, clip.index_revision_id)
                    or not clip.t_start <= ref.t < clip.t_end
                    or abs(ref.t_abs.timestamp() - ref.t - origin) > 0.001
                ):
                    raise ValueError
                result.append(InspectionFrame(ref, item.image))
            if len({f.reference.frame_id for f in result}) != len(result) or len(
                {f.reference.t for f in result}
            ) != len(result):
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise ToolError("Inspection frames do not match the candidate and timeline.") from None
        return sorted(result, key=lambda f: f.reference.t)
