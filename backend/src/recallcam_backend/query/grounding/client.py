"""Authorized, bounded private-frame preparation for HTTP grounding. No encoder weights."""

import ipaddress
import math
import time
from datetime import timedelta
from urllib.parse import urlsplit

from recallcam_backend.query.frame_loading import PrivateClipFrameSource
from recallcam_backend.query.http_adapters import HttpGrounder
from recallcam_backend.query.tools.base import ToolError
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.settings import Settings


def private_endpoint(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host in {"query-grounding", "localhost", "host.docker.internal"} or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class PrivateHttpGrounder:
    def __init__(
        self,
        client: HttpGrounder,
        frames: PrivateClipFrameSource,
        settings: Settings,
        *,
        clock=time.monotonic,
    ):
        self.client, self.frames, self.settings, self.clock = client, frames, settings, clock

    def ground(self, query, candidate, window):
        return self.ground_with_timeout(
            query, candidate, window, timeout=self.settings.query_grounding_timeout_seconds
        )

    def ground_with_timeout(self, query, candidate, window, *, timeout):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ToolError("The grounding time budget expired.")
        if (
            not private_endpoint(self.client.base_url)
            and not self.settings.query_grounding_external_provider_approved
        ):
            raise ToolError("External grounding requires explicit approval to send footage frames.")
        deadline = self.clock() + min(timeout, self.settings.query_grounding_timeout_seconds)

        def remaining():
            left = deadline - self.clock()
            if left <= 0:
                raise ToolError("The grounding time budget expired.")
            return left

        def evidence(span):
            return EvidenceItem(
                **{name: getattr(span, name) for name in TimeRange.model_fields},
                video_id=candidate.video_id,
                index_revision_id=candidate.index_revision_id,
                clip=ClipReference(
                    producer_version="r06-http/1.0",
                    camera_id=candidate.clip.camera_id,
                    t_start_abs=span.t_start_abs,
                    t_end_abs=span.t_end_abs,
                    chunk_ids=candidate.clip.chunk_ids,
                ),
            )

        original = self.frames.resolver.resolve(evidence(candidate), timeout=remaining())
        original.validate(evidence(candidate))
        start, end = max(0, window.t_start), min(window.t_end, original.source.duration_seconds)
        if end <= start or end - start > self.settings.query_grounding_max_window_seconds:
            raise ToolError("Search for a shorter clip before grounding this window.")
        bounded = TimeRange(
            t_start=start,
            t_end=end,
            t_start_abs=original.source.recording_start + timedelta(seconds=start),
            t_end_abs=original.source.recording_start + timedelta(seconds=end),
        )
        count = math.ceil((end - start) * self.settings.query_grounding_fps)
        if count > self.settings.query_grounding_max_frames:
            raise ToolError("Search for a shorter clip before grounding this window.")
        clip = evidence(bounded)
        frames = self.frames.frames(
            clip, max_frames=count, fps=self.settings.query_grounding_fps, timeout=remaining()
        )
        if not frames:
            raise ToolError("No grounding frames could be decoded.")
        moments = self.client.ground(query, candidate, bounded, frames=frames, timeout=remaining())
        current = self.frames.resolver.resolve(clip, timeout=remaining()).validate(clip)
        if current != original:
            raise ToolError("The grounding recording changed during the request.")
        remaining()
        return moments
