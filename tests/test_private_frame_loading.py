"""Generated media and synthetic publication metadata. No real index or model inference."""

import hashlib
import io
import os
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from test_clip_inspection import REPLY
from test_hybrid_retrieval import plan
from test_indexing_worker import Queue
from test_publication import published

from recallcam_backend.query.authorization import Caller
from recallcam_backend.query.frame_loading import (
    InspectionOriginal,
    PostgresInspectionOriginals,
    PrivateClipFrameSource,
    _run_frame,
)
from recallcam_backend.query.inspection import VLMClipInspector
from recallcam_backend.query.tools import ToolError
from recallcam_shared.contracts.access import Role
from recallcam_shared.contracts.answer import EvidenceItem
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.preparation import VideoSource
from recallcam_shared.database.models import IndexRevision, PublishedIndex, User, Video
from recallcam_shared.inference.vlm import HttpVLMClient
from recallcam_shared.media import probe_video
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable

VIDEO, CAMERA, REV = UUID(int=100), UUID(int=101), UUID(int=102)
T0 = datetime(2026, 12, 18, tzinfo=UTC)


def candidate(original, start=0.2, end=1.8):
    source = original.source
    return EvidenceItem(
        video_id=source.video_id,
        index_revision_id=source.index_revision_id,
        t_start=start,
        t_end=end,
        t_start_abs=source.recording_start + timedelta(seconds=start),
        t_end_abs=source.recording_start + timedelta(seconds=end),
        clip=ClipReference(
            producer_version="fixture/1",
            camera_id=source.camera_id,
            t_start_abs=source.recording_start + timedelta(seconds=start),
            t_end_abs=source.recording_start + timedelta(seconds=end),
            chunk_ids=[f"{source.video_id}-000000"],
        ),
    )


class Resolver:
    def __init__(self, original):
        self.original, self.calls = original, 0

    def resolve(self, clip, *, timeout):
        self.calls += 1
        return self.original


class Store:
    def __init__(self, path):
        self.path, self.calls, self.corrupt = path, [], False

    def download_bounded(self, bucket, key, destination, max_bytes, **kw):
        self.calls.append((bucket, key, kw))
        shutil.copyfile(self.path, destination)
        if self.corrupt:
            data = destination.read_bytes()
            destination.write_bytes(b"X" + data[1:])


@pytest.fixture
def media(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/FFprobe required")
    path = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=10",
            "-t",
            "2",
            "-c:v",
            "mpeg4",
            "-y",
            str(path),
        ],
        check=True,
        timeout=15,
    )
    config = Settings(
        _env_file=None,
        data_dir=tmp_path / "scratch",
        inspection_max_edge=128,
        vlm_model_id="fixture-vision",
    )
    info = probe_video(path, config)
    original = InspectionOriginal(
        VideoSource(
            producer_version="fixture/1",
            video_id=VIDEO,
            camera_id=CAMERA,
            index_revision_id=REV,
            recording_start=T0,
            duration_seconds=info.duration,
            width=info.width,
            height=info.height,
            frame_rate=info.frame_rate,
            source={"bucket": "private", "key": f"videos/{VIDEO}/original.mp4"},
        ),
        path.stat().st_size,
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    return original, path, config


def source_for(media):
    original, path, config = media
    resolver, store = Resolver(original), Store(path)
    return PrivateClipFrameSource(resolver, store, config), resolver, store


def test_extracts_actual_timestamps_resizes_cleans_and_reuses_stable_ids(media):
    source, resolver, store = source_for(media)
    clip = candidate(media[0], 0.23, 1.73)
    frames = source.frames(clip, max_frames=3, timeout=10)
    assert len(frames) == 3 and resolver.calls == 2
    for frame, expected in zip(frames, [0.3, 0.8, 1.3], strict=True):
        assert frame.reference.t == pytest.approx(expected)
        assert frame.reference.t_abs == T0 + timedelta(seconds=expected)
        assert frame.reference.width <= 128 and frame.reference.height <= 128
        assert frame.image.data.startswith(b"\x89PNG\r\n\x1a\n")
        assert frame.reference.storage is None and frame.reference.source_frame_index is None
    again = source.frames(clip, max_frames=3, timeout=10)
    assert [f.reference.frame_id for f in frames] == [f.reference.frame_id for f in again]
    assert not list(media[2].data_dir.iterdir())
    assert store.calls[0][0:2] == ("private", f"videos/{VIDEO}/original.mp4")


def test_real_decoder_connects_to_inspector_via_mocked_http(media):
    import json

    source, _, _ = source_for(media)
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"output": [{"type": "message", "content": json.dumps(REPLY)}]}
        )

    settings = media[2].model_copy(
        update={
            "vlm_base_url": "http://model.test",
            "vlm_api_style": "lmstudio-native",
            "vlm_model_id": "fixture-vision",
            "vlm_max_retries": 0,
        }
    )
    with HttpVLMClient(settings, transport=httpx.MockTransport(handler)) as client:
        result = VLMClipInspector(client, source, max_frames=2).inspect(
            candidate(media[0]),
            user_question="Is a red backpack visible?",
            focus="Check the bag.",
            timeout=10,
        )
    assert len(result.frames) == 2 and len(seen) == 1
    assert len([item for item in seen[0]["input"] if item["type"] == "image"]) == 2


@pytest.mark.parametrize("change", ["hash", "size", "scope", "timeline", "path", "limit"])
def test_invalid_originals_never_yield_frames_and_clean_up(media, change):
    source, resolver, store = source_for(media)
    original = media[0]
    if change == "hash":
        store.corrupt = True
    if change == "size":
        resolver.original = replace(original, byte_size=original.byte_size + 1)
    if change == "scope":
        resolver.original = replace(
            original, source=original.source.model_copy(update={"index_revision_id": uuid4()})
        )
    if change == "timeline":
        resolver.original = replace(
            original,
            source=original.source.model_copy(
                update={"recording_start": T0 + timedelta(seconds=10)}
            ),
        )
    if change == "path":
        resolver.original = replace(
            original,
            source=original.source.model_copy(
                update={
                    "source": original.source.source.model_copy(update={"key": "other/secret.mp4"})
                }
            ),
        )
    if change == "limit":
        source.settings = source.settings.model_copy(update={"inspection_max_original_bytes": 1024})
    with pytest.raises(ToolError):
        source.frames(candidate(original), max_frames=2, timeout=10)
    assert not source.settings.data_dir.exists() or not list(source.settings.data_dir.iterdir())
    if change in {"scope", "timeline", "path", "limit"}:
        assert not store.calls


def test_revocation_during_load_prevents_model_request(media):
    import json

    source, resolver, _ = source_for(media)
    original_resolve = resolver.resolve

    def resolve(clip, **kw):
        if resolver.calls:
            raise ToolError("Recording revoked.")
        return original_resolve(clip, **kw)

    resolver.resolve = resolve
    handler = Mock(
        return_value=httpx.Response(
            200, json={"output": [{"type": "message", "content": json.dumps(REPLY)}]}
        )
    )
    with HttpVLMClient(media[2], transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ToolError, match="revoked"):
            VLMClipInspector(client, source, max_frames=1).inspect(
                candidate(media[0]), user_question="Is a person visible?", focus="Look.", timeout=10
            )
    handler.assert_not_called()
    assert not list(source.settings.data_dir.iterdir())


def test_storage_failure_and_expired_budget_are_errors_not_empty_frames(media):
    source, resolver, store = source_for(media)
    store.download_bounded = Mock(side_effect=StorageUnavailable("secret-storage-key"))
    with pytest.raises(ToolError) as error:
        source.frames(candidate(media[0]), max_frames=1, timeout=10)
    assert "secret" not in str(error.value)
    assert not list(source.settings.data_dir.iterdir())
    for timeout in [0, -1, float("nan"), float("inf"), True]:
        with pytest.raises(ToolError):
            source.frames(candidate(media[0]), max_frames=1, timeout=timeout)


def sql_source(database):
    claim = published(database, Queue())
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id)
        revision = session.get(IndexRevision, claim.context.index_revision_id)
        # Synthetic metadata fixture only. There is no actual index behind this receipt.
        video.object_key = revision.source_key = f"videos/{video.video_id}/original.mp4"
        user = User(
            email=f"{uuid4()}@example.test",
            display_name="Fixture",
            password_hash="unused",
            role="operator",
        )
        session.add(user)
        session.flush()
        caller = Caller(user.user_id, Role.OPERATOR)
        current = plan(camera_ids=[str(video.camera_id)])
        resolver = PostgresInspectionOriginals(database, caller, current)
        original = InspectionOriginal(
            VideoSource(
                producer_version="fixture/1",
                video_id=video.video_id,
                camera_id=video.camera_id,
                index_revision_id=revision.index_revision_id,
                recording_start=video.recording_start,
                duration_seconds=video.duration_seconds,
                width=video.width,
                height=video.height,
                frame_rate=video.frame_rate,
                source={"bucket": video.source_bucket, "key": video.object_key},
            ),
            video.byte_size,
            video.sha256,
        )
    return resolver, original


def test_postgres_resolver_requires_publication_and_rechecks_account(database):
    resolver, original = sql_source(database)
    clip = candidate(original)
    assert resolver.resolve(clip, timeout=5).source.source.key == original.source.source.key
    with database.begin() as session:
        session.get(User, resolver.caller.user_id).is_active = False
    with pytest.raises(ToolError, match="account"):
        resolver.resolve(clip, timeout=5)


def test_postgres_resolver_rejects_unpublished_and_stale_candidates(database):
    resolver, original = sql_source(database)
    with pytest.raises(ToolError):
        resolver.resolve(
            candidate(
                replace(
                    original,
                    source=original.source.model_copy(update={"index_revision_id": uuid4()}),
                )
            ),
            timeout=5,
        )
    with database.begin() as session:
        session.delete(session.get(PublishedIndex, original.source.video_id))
    with pytest.raises(ToolError):
        resolver.resolve(candidate(original), timeout=5)


def test_postgres_time_scope_requires_whole_candidate_inside_query(database):
    resolver, original = sql_source(database)
    window = {
        "t_start_abs": original.source.recording_start + timedelta(seconds=1),
        "t_end_abs": original.source.recording_start + timedelta(seconds=5),
        "timezone": "UTC",
    }
    resolver = replace(
        resolver, plan=plan(camera_ids=[str(original.source.camera_id)], time_range=window)
    )
    with pytest.raises(ToolError, match="scope"):
        resolver.resolve(candidate(original, 0.5, 2), timeout=5)


class Body(io.BytesIO):
    def set_socket_timeout(self, timeout):
        assert 0 < timeout <= 5


@pytest.mark.parametrize(
    "payload,expected,success", [(b"abc", 3, True), (b"ab", 3, False), (b"abcd", 3, False)]
)
def test_bounded_s3_exact_size_and_body_client_closure(
    tmp_path, monkeypatch, payload, expected, success
):
    body = Body(payload)
    client = SimpleNamespace(
        get_object=lambda **kw: {"Body": body, "ContentLength": expected}, close=Mock()
    )
    monkeypatch.setattr("recallcam_shared.storage.s3.boto3.client", lambda *a, **kw: client)
    storage = object.__new__(S3Storage)
    storage._endpoint, storage._arguments = "http://storage.test", {}
    if success:
        storage.download_bounded(
            "private", "original", tmp_path / "file", 10, expected_bytes=expected, timeout_seconds=5
        )
        assert (tmp_path / "file").read_bytes() == payload
    else:
        with pytest.raises(StorageUnavailable):
            storage.download_bounded(
                "private",
                "original",
                tmp_path / "file",
                10,
                expected_bytes=expected,
                timeout_seconds=5,
            )
    assert body.closed
    client.close.assert_called_once()


@pytest.mark.parametrize("kind", ["mpeg", "offset", "vfr"])
def test_nonzero_container_pts_mpeg_and_variable_frame_rate(media, kind):
    original, path, settings = media
    destination = path.with_name("different.mpg" if kind == "mpeg" else "different.mp4")
    options = {
        "mpeg": ["-r", "25", "-c:v", "mpeg2video", "-f", "mpeg"],
        "offset": ["-c:v", "mpeg4", "-output_ts_offset", "5"],
        "vfr": ["-vf", "select='not(mod(n,3))'", "-fps_mode", "vfr", "-c:v", "mpeg4"],
    }[kind]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), *options, "-y", str(destination)],
        check=True,
        timeout=15,
    )
    info = probe_video(destination, settings)
    source = original.source.model_copy(
        update={"duration_seconds": info.duration, "frame_rate": info.frame_rate}
    )
    original = InspectionOriginal(
        source, destination.stat().st_size, hashlib.sha256(destination.read_bytes()).hexdigest()
    )
    loader = PrivateClipFrameSource(Resolver(original), Store(destination), settings)
    frames = loader.frames(candidate(original, 0.2, 1.7), max_frames=3, timeout=10)
    assert 1 <= len(frames) <= 3
    assert all(0.2 <= f.reference.t < 1.7 for f in frames)
    assert all(f.reference.t_abs == T0 + timedelta(seconds=f.reference.t) for f in frames)
    if kind == "offset":
        assert info.container_start == 5
        assert frames[0].reference.t == pytest.approx(0.2, abs=0.001)


def test_deadline_consumed_by_download_prevents_decoding_and_cleans(media):
    loader, _, store = source_for(media)
    now = [0.0]
    loader.clock = lambda: now[0]
    copy = store.download_bounded

    def slow(*args, **kw):
        copy(*args, **kw)
        now[0] = 3

    store.download_bounded = slow
    with pytest.raises(ToolError, match="expired"):
        loader.frames(candidate(media[0]), max_frames=1, timeout=1)
    assert not list(loader.settings.data_dir.iterdir())


def test_decoder_deadline_and_diagnostic_cap_reap_processes():
    import sys

    with pytest.raises(ToolError, match="time budget"):
        _run_frame([sys.executable, "-c", "import time; time.sleep(5)"], 0.05)
    with pytest.raises(ToolError) as error:
        _run_frame([sys.executable, "-c", "import sys; sys.stderr.write('private-url'*10000)"], 5)
    assert "private-url" not in str(error.value)


def test_real_private_object_stream_has_bounded_socket_reads(media, tmp_path):
    if not os.environ.get("RECALLCAM_TEST_DATABASE_URL"):
        pytest.skip("Full local gate provides isolated object storage.")
    settings = Settings()
    storage = S3Storage(settings)
    prefix = f"frame-loader-tests/{uuid4()}/"
    try:
        storage.upload(media[1], settings.s3_bucket, prefix + "original.mp4", "video/mp4")
        destination = tmp_path / "downloaded.mp4"
        storage.download_bounded(
            settings.s3_bucket,
            prefix + "original.mp4",
            destination,
            media[0].byte_size,
            expected_bytes=media[0].byte_size,
            timeout_seconds=10,
        )
        assert hashlib.sha256(destination.read_bytes()).hexdigest() == media[0].sha256
    finally:
        storage.delete_prefix(settings.s3_bucket, prefix)
        storage.client.close()
        storage.signer.close()


def test_grounding_samples_fixed_rate_on_the_original_timeline(media):
    source, _, _ = source_for(media)
    original = media[0]
    frames = source.frames(candidate(original, start=0, end=1.8), max_frames=2, fps=1, timeout=10)
    assert [f.reference.t for f in frames] == pytest.approx([0, 1], abs=0.001)
    assert not list(source.settings.data_dir.iterdir())
