"""R07 trained grounding: model predictions inside a window -> R01 GroundedMoment records.

The model (QD-DETR/CG-DETR family through Lighthouse, or another moment-retrieval
model) sits behind `MomentPredictor`. Where it runs (backend process or a separate
HTTP service like the VLM) is an integration decision with Mohamed Elgheith; this
adapter only fixes the application contract, identical to the R06 baseline.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol
from uuid import UUID

from recallcam_backend.query.grounding.metrics import iou
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.query import GroundedMoment, GroundingMethod, RankedCandidate

PRODUCER_VERSION = "r07-grounding/0.1"


@dataclass(frozen=True)
class GroundingRequest:
    query: str
    video_id: UUID
    index_revision_id: UUID
    camera_id: UUID
    window: TimeRange  # recording-relative and absolute bounds of the clip to inspect


@dataclass(frozen=True)
class MomentPrediction:
    windows: Sequence[tuple[float, float, float]]  # (start, end, score), seconds from window start
    saliency: Sequence[float] | None = None  # one value per clip step, any scale


class MomentPredictor(Protocol):
    model_version: str
    max_window_seconds: float

    def predict(self, request: GroundingRequest) -> MomentPrediction: ...


ChunkLookup = Callable[[UUID, UUID, float, float], list[str]]


def candidate_chunks(candidate: RankedCandidate) -> ChunkLookup:
    """Default citation lookup: the candidate's chunks, only for moments overlapping it.

    Replace with a P06 chunk-boundary lookup to cite padded regions precisely.
    """

    def lookup(video_id: UUID, revision_id: UUID, start: float, end: float) -> list[str]:
        overlaps = start < candidate.t_end and end > candidate.t_start
        same = (video_id, revision_id) == (candidate.video_id, candidate.index_revision_id)
        return list(candidate.clip.chunk_ids) if overlaps and same else []

    return lookup


@dataclass
class TrainedGrounder:
    predictor: MomentPredictor
    top_n: int = 3
    min_duration: float = 0.5
    nms_iou: float = 0.7

    def ground(
        self,
        query: str,
        candidate: RankedCandidate,
        window: TimeRange,
        chunks: ChunkLookup | None = None,
    ) -> list[GroundedMoment]:
        duration = window.t_end - window.t_start
        if duration > self.predictor.max_window_seconds:
            raise ValueError(
                f"Window of {duration:.1f}s exceeds the model limit of "
                f"{self.predictor.max_window_seconds:.0f}s."
            )
        if not (window.t_start <= candidate.t_start and candidate.t_end <= window.t_end):
            raise ValueError("Grounding window must contain its candidate.")
        lookup = chunks or candidate_chunks(candidate)
        prediction = self.predictor.predict(
            GroundingRequest(
                query=query,
                video_id=candidate.video_id,
                index_revision_id=candidate.index_revision_id,
                camera_id=candidate.clip.camera_id,
                window=window,
            )
        )
        saliency = _normalize(prediction.saliency)
        moments = []
        for start, end, score in self._select(prediction.windows, duration):
            t_start, t_end = window.t_start + start, window.t_start + end
            chunk_ids = lookup(candidate.video_id, candidate.index_revision_id, t_start, t_end)
            if not chunk_ids:
                continue  # never emit a moment that cannot be cited
            begin = window.t_start_abs + timedelta(seconds=start)
            finish = window.t_start_abs + timedelta(seconds=end)
            moments.append(
                GroundedMoment(
                    producer_version=PRODUCER_VERSION,
                    t_start=t_start,
                    t_end=t_end,
                    t_start_abs=begin,
                    t_end_abs=finish,
                    candidate_id=candidate.candidate_id,
                    video_id=candidate.video_id,
                    index_revision_id=candidate.index_revision_id,
                    window=window,
                    offset_start=start,
                    offset_end=end,
                    clip=ClipReference(
                        producer_version=PRODUCER_VERSION,
                        camera_id=candidate.clip.camera_id,
                        t_start_abs=begin,
                        t_end_abs=finish,
                        chunk_ids=chunk_ids,
                    ),
                    score=score,
                    method=GroundingMethod.TRAINED,
                    model_version=self.predictor.model_version,
                    saliency=saliency,
                )
            )
        return moments

    def _select(self, raw, duration: float) -> list[tuple[float, float, float]]:
        cleaned = []
        for start, end, score in raw:
            start, end = max(0.0, float(start)), min(duration, float(end))
            if end - start >= self.min_duration:
                cleaned.append((start, end, min(max(float(score), 0.0), 1.0)))
        cleaned.sort(key=lambda w: w[2], reverse=True)
        kept: list[tuple[float, float, float]] = []
        for item in cleaned:  # non-maximum suppression
            if all(iou(item[:2], other[:2]) < self.nms_iou for other in kept):
                kept.append(item)
            if len(kept) == self.top_n:
                break
        return kept


def _normalize(values: Sequence[float] | None) -> list[float] | None:
    if not values:
        return None
    low, high = min(values), max(values)
    if high == low:
        return [0.0 for _ in values]
    return [(v - low) / (high - low) for v in values]
