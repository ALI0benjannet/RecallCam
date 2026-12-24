"""Configured query encoders and temporal grounding; no model weights in the API.

Embedding services implement OpenAI's /embeddings shape. Grounding is the normalized
RecallCam /ground port documented in Investigation_Runtime.md, not a vendor payload.
"""

import base64
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic, sleep

import httpx

from recallcam_backend.query.tools.base import ToolError
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.query import GroundedMoment, RankedCandidate

UNAVAILABLE = "The query embedding service is unavailable or incompatible."


def _retry_delay(response: httpx.Response, default: float) -> float:
    value = response.headers.get("Retry-After")
    try:
        return max(0.05, float(value)) if value is not None else default
    except ValueError:
        return default


@dataclass
class HttpQueryEncoder:
    client: httpx.Client
    base_url: str
    model: str
    embedding_space: str
    dimensions: int
    prefix: str = ""
    model_version: str = ""
    warmup_timeout: float = 0.0
    retry_seconds: float = 1.0
    clock: Callable[[], float] = field(default=monotonic, repr=False)
    pause: Callable[[float], None] = field(default=sleep, repr=False)
    _warmup_exhausted: bool = field(default=False, init=False, repr=False)

    def _wait_for_retry(self, deadline: float, delay: float) -> bool:
        remaining = deadline - self.clock()
        if remaining <= 0:
            return False
        self.pause(min(delay, remaining))
        return self.clock() < deadline

    def _exhausted(self) -> ToolError:
        # A loading service holds its lock while the model loads; do not make another
        # retriever or query rewrite repeat the same long wait in this search.
        self._warmup_exhausted = True
        return ToolError(UNAVAILABLE)

    def encode(self, texts: list[str]) -> list[list[float]]:
        if self._warmup_exhausted:
            raise ToolError(UNAVAILABLE)
        deadline = self.clock() + self.warmup_timeout if self.warmup_timeout > 0 else None
        while True:
            try:
                response = self.client.post(
                    self.base_url.rstrip("/") + "/embeddings",
                    json={"model": self.model, "input": [self.prefix + text for text in texts]},
                )
                if response.status_code == 429 and deadline is not None:
                    if not self._wait_for_retry(
                        deadline, _retry_delay(response, self.retry_seconds)
                    ):
                        raise self._exhausted()
                    continue
                response.raise_for_status()
                document = response.json()
                if self.model_version:
                    expected = {
                        "model": self.model,
                        "model_version": self.model_version,
                        "embedding_space": self.embedding_space,
                        "dimensions": self.dimensions,
                    }
                    if any(document.get(key) != value for key, value in expected.items()):
                        raise ValueError(
                            "Query encoder identity differs from the index configuration"
                        )
                data = sorted(document["data"], key=lambda item: item["index"])
                if [item["index"] for item in data] != list(range(len(texts))):
                    raise ValueError("Wrong embedding indices")
                vectors = []
                for item in data:
                    vector = item["embedding"]
                    if len(vector) != self.dimensions or any(
                        isinstance(v, bool)
                        or not isinstance(v, (float, int))
                        or not math.isfinite(v)
                        for v in vector
                    ):
                        raise ValueError("Invalid embedding vector")
                    norm = math.sqrt(math.fsum(v * v for v in vector))
                    if not math.isfinite(norm) or norm <= 0:
                        raise ValueError("Zero embedding vector")
                    vectors.append([v / norm for v in vector])
                return vectors
            except httpx.ReadTimeout:
                # The service keeps loading after the client timeout and later replies 429
                # (busy) or scoped vectors; wait within the caller's first-query budget.
                if deadline is not None and self._wait_for_retry(deadline, self.retry_seconds):
                    continue
                if deadline is not None:
                    raise self._exhausted() from None
                raise ToolError(UNAVAILABLE) from None
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                raise ToolError(UNAVAILABLE) from None


@dataclass
class HttpGrounder:
    client: httpx.Client
    base_url: str

    def ground(
        self,
        query: str,
        candidate: RankedCandidate,
        window: TimeRange,
        *,
        frames=None,
        timeout: float | None = None,
    ) -> list[GroundedMoment]:
        try:
            body = {
                "query": query,
                "candidate": candidate.model_dump(mode="json"),
                "window": window.model_dump(mode="json"),
            }
            if frames is not None:
                body["frames"] = [
                    {
                        "reference": frame.reference.model_dump(mode="json"),
                        "png": base64.b64encode(frame.image.data).decode("ascii"),
                    }
                    for frame in frames
                ]
            options = {"timeout": timeout} if timeout is not None else {}
            response = self.client.post(
                self.base_url.rstrip("/") + "/ground",
                json=body,
                **options,
            )
            response.raise_for_status()
            items = response.json()["moments"]
            if not isinstance(items, list) or len(items) > 20:
                raise ValueError("Invalid grounding result size")
            moments = [GroundedMoment.model_validate(item) for item in items]
            for moment in moments:
                if (
                    moment.candidate_id != candidate.candidate_id
                    or moment.video_id != candidate.video_id
                    or moment.index_revision_id != candidate.index_revision_id
                    or moment.clip.camera_id != candidate.clip.camera_id
                    or not set(moment.clip.chunk_ids) <= set(candidate.clip.chunk_ids)
                    or not window.t_start <= moment.t_start < moment.t_end <= window.t_end
                    or not window.t_start_abs
                    <= moment.t_start_abs
                    < moment.t_end_abs
                    <= window.t_end_abs
                    or not math.isclose(
                        (moment.t_start_abs - candidate.t_start_abs).total_seconds(),
                        moment.t_start - candidate.t_start,
                        abs_tol=0.002,
                    )
                    or not math.isclose(
                        (moment.t_end_abs - candidate.t_end_abs).total_seconds(),
                        moment.t_end - candidate.t_end,
                        abs_tol=0.002,
                    )
                ):
                    raise ValueError("Grounding escaped its candidate window")
            return moments
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise ToolError(
                "The temporal grounding service is unavailable or incompatible."
            ) from None
