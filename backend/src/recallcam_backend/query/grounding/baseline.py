"""R06 baseline grounding: query/frame similarity curve, smoothing and thresholds.

Within a candidate window, each sampled frame (1 per second by default) is compared
with the query in one shared embedding space (P10 SigLIP). The curve is calibrated to a
match probability when the encoder exposes SigLIP's logit scale and bias, smoothed with
a centred moving average, then cut at a threshold relative to its peak. Runs above the
threshold, after closing short gaps, become moments in recording, window-relative and
absolute time. The output contract is R01 `GroundedMoment`, identical to R07.
"""

import hashlib
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Protocol

from recallcam_backend.query.grounding.trained import (
    ChunkLookup,
    GroundingRequest,
    candidate_chunks,
)
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.query import GroundedMoment, GroundingMethod, RankedCandidate

PRODUCER_VERSION = "r06-grounding/0.1"


class GroundingInputError(ValueError):
    pass


@dataclass(frozen=True)
class FrameSample:
    t: float  # recording-relative seconds
    vector: Sequence[float]  # unit vector in the encoder's embedding space


class FrameSamples(Protocol):
    """Frame vectors of a window: decoded and encoded on demand, or read from an index."""

    embedding_space: str

    def samples(self, request: GroundingRequest, fps: float) -> Sequence[FrameSample]: ...


class QueryEncoder(Protocol):
    """Text side of the frame encoder; SigLIP also exposes `logit_scale` and `logit_bias`."""

    model: str
    model_version: str
    embedding_space: str

    def encode(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class BaselineParams:
    fps: float = 1.0
    smoothing_seconds: float = 3.0
    relative_threshold: float = 0.6  # between the window's lowest and highest smoothed value
    min_peak: float = 0.0  # abstain when the best smoothed value stays below this
    merge_gap_seconds: float = 2.0
    min_duration: float = 1.0
    top_n: int = 3
    max_window_seconds: float = 300.0

    def __post_init__(self) -> None:
        if not (0 < self.fps <= 10 and 0 <= self.smoothing_seconds <= 60):
            raise GroundingInputError("Sampling rate or smoothing is out of range.")
        if not (0 < self.relative_threshold < 1 and 0 <= self.min_peak < 1):
            raise GroundingInputError("Thresholds must lie in (0, 1).")
        if self.merge_gap_seconds < 0 or self.min_duration < 0 or self.top_n < 1:
            raise GroundingInputError("Gap, duration and top_n must be non-negative.")

    @property
    def tag(self) -> str:
        """Short, stable fingerprint recorded in each moment's model_version."""
        text = ",".join(f"{k}={v}" for k, v in sorted(asdict(self).items()))
        return hashlib.sha256(text.encode()).hexdigest()[:8]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(math.fsum(x * x for x in a)) * math.sqrt(math.fsum(y * y for y in b))
    if norm == 0:
        raise GroundingInputError("Zero vector in the similarity curve.")
    return dot / norm


def calibrate(
    similarities: Sequence[float], scale: float | None, bias: float | None
) -> list[float]:
    """SigLIP match probability sigmoid(scale * cos + bias); otherwise (cos + 1) / 2."""
    if scale is None or bias is None:
        return [(value + 1) / 2 for value in similarities]
    return [1 / (1 + math.exp(-(scale * value + bias))) for value in similarities]


def smooth(values: Sequence[float], width: int) -> list[float]:
    """Centred moving average over `width` samples, shrinking at the edges."""
    if width <= 1:
        return list(values)
    half = width // 2
    out = []
    for i in range(len(values)):
        part = values[max(0, i - half) : i + half + 1]
        out.append(math.fsum(part) / len(part))
    return out


def segments(
    times: Sequence[float],
    values: Sequence[float],
    window: tuple[float, float],
    params: BaselineParams,
) -> list[tuple[float, float, float]]:
    """(start, end, score) runs above the threshold, recording time, best first."""
    if len(times) < 2:
        return []
    peak, floor = max(values), min(values)
    if peak < params.min_peak or peak - floor <= 1e-9:
        return []  # nothing matches, or the curve is flat: no moment can be told apart
    threshold = floor + params.relative_threshold * (peak - floor)
    step = 1 / params.fps
    runs: list[list[int]] = []
    for i, value in enumerate(values):
        if value < threshold:
            continue
        if runs and times[i] - times[runs[-1][-1]] <= step + params.merge_gap_seconds + 1e-9:
            runs[-1].append(i)
        else:
            runs.append([i])
    found = []
    for run in runs:
        start = max(window[0], times[run[0]] - step / 2)
        end = min(window[1], times[run[-1]] + step / 2)
        if end - start >= params.min_duration:
            found.append((start, end, max(values[run[0] : run[-1] + 1])))
    found.sort(key=lambda item: item[2], reverse=True)
    return found[: params.top_n]


@dataclass
class BaselineGrounder:
    """Implements the R09 `Grounder` port with the R06 baseline."""

    encoder: QueryEncoder
    frames: FrameSamples
    params: BaselineParams = BaselineParams()

    @property
    def model_version(self) -> str:
        return f"{self.encoder.model}@{self.encoder.model_version}+r06/{self.params.tag}"

    def curve(self, query: str, request: GroundingRequest) -> tuple[list[float], list[float]]:
        """Sample times and smoothed calibrated scores inside the window."""
        if self.frames.embedding_space != self.encoder.embedding_space:
            raise GroundingInputError("Frame and query vectors come from different spaces.")
        window = request.window
        samples = sorted(
            (
                s
                for s in self.frames.samples(request, self.params.fps)
                if window.t_start <= s.t <= window.t_end
            ),
            key=lambda s: s.t,
        )
        if not samples:
            return [], []
        query_vector = self.encoder.encode([query])[0]
        similarities = [cosine(query_vector, s.vector) for s in samples]
        scores = calibrate(
            similarities,
            getattr(self.encoder, "logit_scale", None),
            getattr(self.encoder, "logit_bias", None),
        )
        width = max(1, round(self.params.smoothing_seconds * self.params.fps))
        return [s.t for s in samples], smooth(scores, width)

    def ground(
        self,
        query: str,
        candidate: RankedCandidate,
        window: TimeRange,
        chunks: ChunkLookup | None = None,
    ) -> list[GroundedMoment]:
        duration = window.t_end - window.t_start
        if duration > self.params.max_window_seconds:
            raise GroundingInputError(
                f"Window of {duration:.1f}s exceeds the baseline limit of "
                f"{self.params.max_window_seconds:.0f}s."
            )
        if not (window.t_start <= candidate.t_start and candidate.t_end <= window.t_end):
            raise GroundingInputError("Grounding window must contain its candidate.")
        request = GroundingRequest(
            query=query,
            video_id=candidate.video_id,
            index_revision_id=candidate.index_revision_id,
            camera_id=candidate.clip.camera_id,
            window=window,
        )
        times, values = self.curve(query, request)
        found = segments(times, values, (window.t_start, window.t_end), self.params)
        return self._moments(candidate, window, chunks, found, values)

    def predict(self, query: str, request: GroundingRequest) -> list[tuple[float, float, float]]:
        """Raw (start, end, score) moments in recording time, for evaluation."""
        times, values = self.curve(query, request)
        window = request.window
        return segments(times, values, (window.t_start, window.t_end), self.params)

    def _moments(self, candidate, window, chunks, found, values) -> list[GroundedMoment]:
        lookup = chunks or candidate_chunks(candidate)
        saliency = _unit(values)
        moments = []
        for t_start, t_end, score in found:
            chunk_ids = lookup(candidate.video_id, candidate.index_revision_id, t_start, t_end)
            if not chunk_ids:
                continue  # never emit a moment that cannot be cited
            offset_start, offset_end = t_start - window.t_start, t_end - window.t_start
            begin = window.t_start_abs + timedelta(seconds=offset_start)
            finish = window.t_start_abs + timedelta(seconds=offset_end)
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
                    offset_start=offset_start,
                    offset_end=offset_end,
                    clip=ClipReference(
                        producer_version=PRODUCER_VERSION,
                        camera_id=candidate.clip.camera_id,
                        t_start_abs=begin,
                        t_end_abs=finish,
                        chunk_ids=chunk_ids,
                    ),
                    score=min(max(score, 0.0), 1.0),
                    method=GroundingMethod.BASELINE_SIMILARITY,
                    model_version=self.model_version,
                    saliency=saliency,
                )
            )
        return moments


def _unit(values: Sequence[float]) -> list[float] | None:
    if not values:
        return None
    low, high = min(values), max(values)
    if high == low:
        return [0.0 for _ in values]
    return [(v - low) / (high - low) for v in values]
