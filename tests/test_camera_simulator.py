"""Real local media, virtual camera time and a private in-memory HTTP target."""

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from recallcam_shared.contracts.videos import VideoCreate

SPEC = importlib.util.spec_from_file_location(
    "camera_simulator", Path(__file__).resolve().parents[1] / "scripts/camera_simulator.py"
)
sim = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sim
SPEC.loader.exec_module(sim)
CAMERA = {"camera_id": str(uuid4()), "name": "Lobby", "timezone": "Africa/Tunis"}


def test_two_minutes_across_playlist_and_short_tail():
    a, b = [sim.Source(Path(name), 300 * sim.FPS, 320, 240, False) for name in ("a", "b")]
    clips = list(sim.batches([a, b]))
    assert [sum(part[2] for part in clip) / sim.FPS for clip in clips] == [120] * 5
    assert clips[2] == [(a, 240 * sim.FPS, 60 * sim.FPS), (b, 0, 60 * sim.FPS)]
    assert list(sim.batches([a]))[-1] == [(a, 240 * sim.FPS, 60 * sim.FPS)]


def sample(path, seconds, size, audio=False):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25"]
    if audio:
        command.extend(["-f", "lavfi", "-i", "sine=frequency=400", "-c:a", "aac"])
    subprocess.run([*command, "-t", str(seconds), "-c:v", "libx264", str(path)], check=True)
    return path


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Needs FFmpeg"
)
def test_real_mp4_join_timing_and_raw_upload(tmp_path, monkeypatch):
    files = [
        sample(tmp_path / "first video.mp4", 1.4, "160x90"),
        sample(tmp_path / "second.mp4", 3, "320x180", True),
    ]
    now = 0.0
    run = sim.Simulation(CAMERA, files, seconds=2)

    def wait(seconds):
        nonlocal now
        now += seconds
        return False

    # Pace the simulator independently of FFmpeg's real stop signal and httpx timeouts.
    monkeypatch.setattr(sim, "time", Mock(monotonic=lambda: now))
    run.stop = Mock(is_set=lambda: False, wait=wait)
    original_encode = sim.encode
    monkeypatch.setattr(sim, "encode", lambda *args: original_encode(*args[:-1], Event()))
    drafts = []
    uploaded = []

    def handle(request):
        path = request.url.path
        if path == "/api/auth/login":
            return httpx.Response(
                200,
                json={
                    "access_token": "test",
                    "expires_in": 3600,
                    "user": {"permissions": ["videos:manage"]},
                },
            )
        assert request.headers["authorization"] == "Bearer test"
        if path == "/api/cameras":
            return httpx.Response(200, json={"items": [CAMERA], "total": 1})
        if path == "/api/videos":
            data = json.loads(request.content)
            VideoCreate.model_validate(data)
            assert data["camera_id"] == CAMERA["camera_id"]
            assert now == pytest.approx([2, 4, 4.4][len(drafts)])
            drafts.append(data)
            return httpx.Response(201, json={"video_id": str(len(drafts))})
        assert path == f"/api/videos/{len(drafts)}/content"
        assert (
            len(request.content)
            == drafts[-1]["expected_byte_size"]
            == int(request.headers["Content-Length"])
        )
        clip = tmp_path / f"received{len(drafts)}.mp4"
        clip.write_bytes(request.content)
        uploaded.append(sim.probe(clip))
        return httpx.Response(200, json={"upload_state": "ready", "video_id": str(len(drafts))})

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        api = sim.CameraAPI(client)
        assert sim.connect_camera(api, "test@example.org", "fixture", False) == [CAMERA]
        run.run(api, lambda _: None)
    assert [s.frames for s in uploaded] == [50, 50, 10]
    assert all(s.audio and (s.width, s.height) == (160, 90) for s in uploaded)
    starts = [datetime.fromisoformat(d["recording_start"]) for d in drafts]
    assert [s.astimezone(UTC) for s in starts] == [
        run.started + timedelta(seconds=i) for i in (0, 2, 4)
    ]
    assert run.finished and run.saved == 3 and not run.folder.exists()


@pytest.mark.parametrize("lost", ["registration", "storage"])
def test_lost_acknowledgement_reuses_recording(tmp_path, lost):
    path = tmp_path / "sim-unique.mp4"
    path.write_bytes(b"fixture")
    clip = sim.Clip(path, {"camera_id": "camera", "expected_byte_size": 7})
    requests = []

    def handle(request):
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            if lost == "registration":
                raise httpx.ReadTimeout("lost POST acknowledgement")
            return httpx.Response(201, json={"video_id": "first"})
        if request.url.path == "/api/videos":
            assert request.url.params["search"] == path.name
            return httpx.Response(
                200, json={"items": [{"original_filename": path.name, "video_id": "first"}]}
            )
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "upload_state": "ready" if lost == "storage" else "pending",
                    "camera_id": "camera",
                    "original_filename": path.name,
                    "expected_byte_size": 7,
                },
            )
        if lost == "storage":
            raise httpx.ReadTimeout("lost PUT acknowledgement")
        return httpx.Response(200, json={"video_id": "first", "upload_state": "ready"})

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        api = sim.CameraAPI(client)
        with pytest.raises(httpx.ReadTimeout):
            api.send(clip)
        api.send(clip)
    assert requests.count(("POST", "/api/videos")) == 1
    assert requests.count(("PUT", "/api/videos/first/content")) == 1


def test_pause_keeps_unsent_clip_for_resume(tmp_path, monkeypatch):
    source = sim.Source(tmp_path / "a.mp4", sim.FPS, 80, 80, False)
    monkeypatch.setattr(sim, "probe", lambda _: source)

    def fake_encode(parts, canvas, audio, path, stop):
        path.write_bytes(b"fixture")

    monkeypatch.setattr(sim, "encode", fake_encode)
    session = sim.Simulation(CAMERA, [source.path])

    def pause(message):
        if "Upload in" in message:
            session.stop.set()

    api = Mock()
    session.run(api, pause)
    assert session.saved == 0 and session.pending.path.exists()
    api.send.assert_not_called()
    session.stop.clear()
    session.origin -= 2
    session.run(api, lambda _: None)
    api.send.assert_called_once()
    assert session.finished and not session.folder.exists()


def test_unauthorized_account_cannot_choose_camera():
    def operator(request):
        assert request.url.path == "/api/auth/login"
        return httpx.Response(200, json={"user": {"permissions": ["footage:read"]}})

    with httpx.Client(
        base_url="http://localhost", transport=httpx.MockTransport(operator)
    ) as client:
        with pytest.raises(ValueError, match="administrator"):
            sim.connect_camera(sim.CameraAPI(client), "test@example.org", "fixture", False)


def test_optional_password_retention_renews_long_sessions():
    logins = []

    def handle(request):
        if request.url.path == "/api/auth/login":
            logins.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "user": {"permissions": ["videos:manage"]},
                    "access_token": str(len(logins)),
                    "expires_in": 60,
                },
            )
        assert request.headers["Authorization"] == "Bearer 3"
        return httpx.Response(
            200,
            json={
                "upload_state": "ready",
                "camera_id": "camera",
                "expected_byte_size": 123,
                "original_filename": "clip.mp4",
            },
        )

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        api = sim.CameraAPI(client)
        api.login("test@example.org", "fixture")
        assert api.credentials is None
        api.login("test@example.org", "fixture", renew=True)
        api.renew_at = 0
        api.send(
            sim.Clip(
                Path("clip.mp4"),
                {"camera_id": "camera", "expected_byte_size": 123},
                video_id="saved",
            )
        )
        assert len(logins) == 3
