"""R06 HTTP serving with synthetic frames/vectors. No pretrained model or provider calls."""

import base64
import copy
import json
import struct
import zlib
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from recallcam_backend.query.grounding.client import PrivateHttpGrounder
from recallcam_backend.query.grounding.service import create_app
from recallcam_backend.query.http_adapters import HttpGrounder
from recallcam_backend.query.tools.base import ToolError
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.query import GroundingMethod, RankedResults
from recallcam_shared.settings import Settings

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
AUTH = {"Authorization": "Bearer fixture-ground-key"}


def png():
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    pixels = b"\x00" + b"\xff\x00\x00" * 64
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels * 64))
        + chunk(b"IEND", b"")
    )


class Encoder:
    model, model_version, embedding_space, dimensions = (
        "fixture-model",
        "fixture-revision",
        "fixture-space",
        3,
    )

    def encode_images(self, paths):
        return [[1, 0.1, 0] if 3 <= int(p.stem) <= 6 else [0, 0.1, 1] for p in paths]

    def encode(self, texts):
        return [[1, 0, 0] for _ in texts]


@pytest.fixture
def context(tmp_path):
    candidate = RankedResults.model_validate_json(
        (FIXTURES / "ranked_results.json").read_text()
    ).candidates[0]
    window = TimeRange.model_validate({k: getattr(candidate, k) for k in TimeRange.model_fields})
    profile = json.loads(Path("configs/processing.baseline.json").read_text())
    profile["visual_embedding_model"] = {
        "model_id": Encoder.model,
        "model_version": Encoder.model_version,
        "embedding_space": Encoder.embedding_space,
        "dimensions": 3,
    }
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile))
    settings = Settings(
        _env_file=None,
        query_grounding_profile_path=path,
        query_grounding_api_key="fixture-ground-key",
        query_grounding_max_edge=64,
    )
    frames = []
    for i in range(10):
        frames.append(
            {
                "reference": {
                    "producer_version": "fixture/1",
                    "frame_id": str(uuid4()),
                    "video_id": str(candidate.video_id),
                    "camera_id": str(candidate.clip.camera_id),
                    "index_revision_id": str(candidate.index_revision_id),
                    "t": candidate.t_start + i,
                    "t_abs": (candidate.t_start_abs + timedelta(seconds=i)).isoformat(),
                    "width": 64,
                    "height": 64,
                },
                "png": base64.b64encode(png()).decode(),
            }
        )
    body = {
        "query": "a red object",
        "candidate": candidate.model_dump(mode="json"),
        "window": window.model_dump(mode="json"),
        "frames": frames,
    }
    return settings, candidate, window, body


def test_http_baseline_roundtrip_and_model_reuse(context):
    settings, candidate, window, body = context
    loader = Mock(return_value=Encoder())
    with TestClient(create_app(settings, loader=loader)) as api:
        assert api.get("/health/live").status_code == 200
        assert api.get("/health/ready", headers=AUTH).status_code == 503
        assert api.post("/ground", json=body).status_code == 401
        loader.assert_not_called()
        for _ in range(2):
            reply = api.post("/ground", json=body, headers=AUTH)
            assert reply.status_code == 200, reply.text
            moments = reply.json()["moments"]
            assert moments and all(
                window.t_start <= m["t_start"] < m["t_end"] <= window.t_end for m in moments
            )
            assert all(
                m["candidate_id"] == str(candidate.candidate_id)
                and m["method"] == GroundingMethod.BASELINE_SIMILARITY
                for m in moments
            )
            assert Encoder.model_version in moments[0]["model_version"]
        loader.assert_called_once()
        assert api.get("/health/ready", headers=AUTH).status_code == 200
        transport = httpx.MockTransport(
            lambda r: httpx.Response(
                200, json=api.post(r.url.path, content=r.content, headers=AUTH).json()
            )
        )
        # The normal HTTP consumer must accept the unchanged R01 moment contract.
        with httpx.Client(transport=transport) as c:
            frames = []
            from recallcam_backend.query.inspection import InspectionFrame
            from recallcam_shared.contracts.preparation import FrameReference
            from recallcam_shared.inference.vlm import VLMImage

            for item in body["frames"]:
                frames.append(
                    InspectionFrame(
                        FrameReference.model_validate(item["reference"]),
                        VLMImage(png(), "image/png"),
                    )
                )
            assert HttpGrounder(c, "http://grounder").ground(
                body["query"], candidate, window, frames=frames
            )


@pytest.mark.parametrize(
    "change",
    ["video", "absolute_time", "order", "coverage", "png", "oversize_window", "blank_query"],
)
def test_invalid_scope_timing_and_payloads_do_not_load_models(context, change):
    settings, _, _, body = context
    body = copy.deepcopy(body)
    loader = Mock()
    if change == "video":
        body["frames"][0]["reference"]["video_id"] = str(uuid4())
    elif change == "absolute_time":
        body["frames"][0]["reference"]["t_abs"] = "2000-01-01T00:00:00Z"
    elif change == "order":
        body["frames"][1]["reference"]["t"] = body["frames"][0]["reference"]["t"]
    elif change == "coverage":
        body["frames"] = body["frames"][::3]
    elif change == "png":
        body["frames"][0]["png"] = base64.b64encode(b"not a PNG" * 10).decode()
    elif change == "oversize_window":
        settings = settings.model_copy(update={"query_grounding_max_window_seconds": 2})
    elif change == "blank_query":
        body["query"] = " "
    with TestClient(create_app(settings, loader=loader)) as api:
        assert api.post("/ground", json=body, headers=AUTH).status_code == 422
    loader.assert_not_called()


def test_busy_and_missing_cache_fail_truthfully(context, caplog, monkeypatch):
    settings, _, _, body = context
    app = create_app(settings, loader=Mock(side_effect=OSError("private-secret")))
    with TestClient(app) as api:
        with app.state.grounding_service.lock:
            assert api.post("/ground", json=body, headers=AUTH).status_code == 429
        reply = api.post("/ground", json=body, headers=AUTH)
        assert reply.status_code == 503 and "private-secret" not in reply.text + caplog.text
        assert api.get("/health/ready", headers=AUTH).status_code == 503
        monkeypatch.setattr("recallcam_backend.query.grounding.service.MAX_REQUEST_BYTES", 1024)
        assert api.post("/ground", content="x" * 1025, headers=AUTH).status_code == 413


def test_private_grounding_blocks_unapproved_external_frames_before_loading(context):
    settings, candidate, window, _ = context
    source = Mock()
    adapter = Mock(base_url="https://external.invalid")
    grounder = PrivateHttpGrounder(adapter, source, settings)
    with pytest.raises(ToolError, match="approval"):
        grounder.ground("a person", candidate, window)
    source.resolver.resolve.assert_not_called()
    adapter.ground.assert_not_called()


def private_client(context, *, revoked=False, clock=None):
    from types import SimpleNamespace

    from recallcam_backend.query.frame_loading import InspectionOriginal
    from recallcam_shared.contracts.preparation import VideoSource

    settings, candidate, _, body = context
    source = VideoSource(
        producer_version="fixture/1",
        video_id=candidate.video_id,
        camera_id=candidate.clip.camera_id,
        index_revision_id=candidate.index_revision_id,
        recording_start=candidate.t_start_abs - timedelta(seconds=candidate.t_start),
        duration_seconds=12,
        width=64,
        height=64,
        frame_rate=25,
        source={"bucket": "private", "key": f"videos/{candidate.video_id}/original.mp4"},
    )
    original = InspectionOriginal(source, 100, "0" * 64)
    resolver = Mock()
    resolver.resolve.side_effect = [original, ToolError("Recording revoked.")] if revoked else None
    resolver.resolve.return_value = original
    frames = Mock()
    frames.resolver = resolver
    frames.frames.return_value = [
        SimpleNamespace(reference=packet["reference"]) for packet in body["frames"]
    ]
    adapter = Mock(base_url="http://query-grounding:8000")
    adapter.ground.return_value = []
    options = {"clock": clock} if clock else {}
    return PrivateHttpGrounder(adapter, frames, settings, **options), adapter, frames


def test_private_client_clamps_to_original_and_rechecks_after_http(context):
    _, candidate, window, _ = context
    grounder, adapter, frames = private_client(context)
    padded = window.model_copy(
        update={"t_end": 40, "t_end_abs": window.t_start_abs + timedelta(seconds=40)}
    )
    assert grounder.ground("a red object", candidate, padded) == []
    assert adapter.ground.call_args.args[2].t_end == 12
    assert frames.frames.call_args.kwargs["fps"] == 1
    assert frames.frames.call_args.kwargs["max_frames"] == 12
    assert frames.resolver.resolve.call_count == 2


def test_revocation_after_inference_withholds_grounding_results(context):
    _, candidate, window, _ = context
    grounder, adapter, _ = private_client(context, revoked=True)
    with pytest.raises(ToolError, match="revoked"):
        grounder.ground("a red object", candidate, window)
    adapter.ground.assert_called_once()


def test_expired_frame_budget_never_sends_an_http_request(context):
    _, candidate, window, _ = context
    ticks = iter([0, 0, 0, 100])
    grounder, adapter, _ = private_client(context, clock=lambda: next(ticks))
    with pytest.raises(ToolError, match="budget expired"):
        grounder.ground("a red object", candidate, window)
    adapter.ground.assert_not_called()
