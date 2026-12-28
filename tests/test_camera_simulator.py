"""Real local media, virtual camera time and a private in-memory HTTP target."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

SPEC = importlib.util.spec_from_file_location(
    "camera_simulator", Path(__file__).resolve().parents[1] / "scripts/camera_simulator.py"
)
sim = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sim
SPEC.loader.exec_module(sim)
CAMERA = {"camera_id": str(uuid4()), "name": "Lobby", "timezone": "Africa/Tunis"}


def test_resume_preserves_clock_and_order_across_playlist():
    a, b = [sim.Source(Path(name), 300 * sim.FPS, 320, 240, False) for name in ("a", "b")]
    assert sim.remaining([a, b], 240 * sim.FPS) == [
        (a, 240 * sim.FPS, 60 * sim.FPS),
        (b, 0, 300 * sim.FPS),
    ]
    assert sim.remaining([a, b], 300 * sim.FPS) == [(b, 0, 300 * sim.FPS)]
    assert not sim.remaining([a, b], 600 * sim.FPS)


def sample(path, seconds, size, audio=False):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25"]
    if audio:
        command.extend(["-f", "lavfi", "-i", "sine=frequency=400", "-c:a", "aac"])
    subprocess.run([*command, "-t", str(seconds), "-c:v", "libx264", str(path)], check=True)
    return path


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Needs FFmpeg"
)
def test_mp4_playlist_is_one_real_time_rtsp_publisher(tmp_path):
    inputs = [
        sample(tmp_path / "first video.mp4", 0.6, "160x90"),
        sample(tmp_path / "second.mp4", 1, "320x180", True),
    ]
    sources = [sim.probe(path) for path in inputs]
    url = "rtsp://sim:test@127.0.0.1:8554/sim/testing"
    command = sim.publisher_command(sim.remaining(sources, 0), (160, 90), True, url)
    assert command.count(url) == 1
    assert command[command.index("-rtsp_transport") + 1] == "tcp"
    assert command[command.index("-f") + 1] == "rtsp"
    assert "realtime" in command[command.index("-filter_complex") + 1]
    # Exercise the identical filter graph with a local sink, no listener needed in unit CI.
    output = tmp_path / "joined.mp4"
    subprocess.run([*command[: command.index("-progress")], str(output)], check=True, timeout=15)
    joined = sim.probe(output)
    assert joined.frames == sum(source.frames for source in sources)
    assert joined.audio and (joined.width, joined.height) == (160, 90)


def test_simulator_only_requests_a_publish_grant_over_http():
    def handle(request):
        assert request.method == "POST"
        assert request.url.path == f"/api/cameras/{CAMERA['camera_id']}/publish"
        assert request.content == b""
        return httpx.Response(201, json={"path": "sim/example", "password": "temporary"})

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        assert sim.CameraAPI(client, 18554).publish(CAMERA["camera_id"]) == (
            "rtsp://sim:temporary@127.0.0.1:18554/sim/example"
        )


def test_stop_before_connection_does_not_request_a_grant():
    run = sim.Simulation(CAMERA, [Path("fixture.mp4")])
    run.stop.set()
    api = Mock()
    run.run(api, lambda _: None)
    api.publish.assert_not_called()
    assert not run.finished and run.played == 0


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
        return httpx.Response(201, json={"path": "sim/example", "password": "temporary"})

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        api = sim.CameraAPI(client)
        api.login("test@example.org", "fixture")
        assert api.credentials is None
        api.login("test@example.org", "fixture", renew=True)
        api.renew_at = 0
        assert "temporary" in api.publish(CAMERA["camera_id"])
        assert len(logins) == 3
