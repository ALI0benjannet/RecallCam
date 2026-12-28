"""RecallCam desktop simulator. Replay a local playlist over RTSP."""

import argparse
import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

import httpx

FPS = 25
MEDIA_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", "mov,avi,matroska,webm,mpeg"]


@dataclass(frozen=True)
class Source:
    path: Path
    frames: int
    width: int
    height: int
    audio: bool


def probe(path: Path) -> Source:
    if not path.is_file():
        raise ValueError(f"Missing local video: {path.name}")
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            *MEDIA_INPUT,
            "-show_entries",
            "stream=codec_type,duration,width,height:format=duration",
            "-of",
            "json",
            str(path.resolve()),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    info = json.loads(result.stdout)
    streams = info["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if not video:
        raise ValueError(f"No video stream in {path.name}.")
    seconds = video.get("duration") or info["format"].get("duration")
    frames = round(float(seconds or 0) * FPS)
    if frames < 1:
        raise ValueError(f"Missing usable duration for {path.name}.")
    return Source(
        path.resolve(),
        frames,
        video["width"],
        video["height"],
        any(s["codec_type"] == "audio" for s in streams),
    )


def remaining(sources: list[Source], played: int):
    """Trim just the beginning of a resumed playlist. Keep one continuous RTSP session."""
    parts = []
    for source in sources:
        offset = min(played, source.frames)
        played -= offset
        if offset < source.frames:
            parts.append((source, offset, source.frames - offset))
    return parts


def publisher_command(parts, canvas: tuple[int, int], audio: bool, url: str):
    """Normalize each input as before, then pace the joined stream on one media clock."""
    width, height = canvas
    cmd = ["ffmpeg", "-stdin", "-xerror", "-v", "error", "-y", "-filter_complex_threads", "2"]
    filters, labels = [], []
    for n, (source, offset, count) in enumerate(parts):
        duration = count / FPS
        cmd.extend(
            [*MEDIA_INPUT, "-ss", str(offset / FPS), "-t", str(duration), "-i", str(source.path)]
        )
        filters.append(
            f"[{n}:v:0]setpts=PTS-STARTPTS,fps={FPS},"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
            f"trim=end_frame={count}[v{n}]"
        )
        labels.append(f"[v{n}]")
        if audio:
            sound = (
                f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo,apad"
                if source.audio
                else "anullsrc=r=48000:cl=stereo"
            )
            filters.append(f"{sound},atrim=duration={duration},asetpts=PTS-STARTPTS[a{n}]")
            labels.append(f"[a{n}]")
    filters.append(
        "".join(labels) + f"concat=n={len(parts)}:v=1:a={int(audio)}[v]" + ("[a]" if audio else "")
    )
    # Pace after concat so later inputs neither run ahead nor restart the publisher.
    filters.append("[v]realtime[live]")
    cmd.extend(["-filter_complex", ";".join(filters), "-map", "[live]"])
    if audio:
        cmd.extend(["-map", "[a]", "-c:a", "aac"])
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-tune",
            "zerolatency",
            "-crf",
            "18",
            "-g",
            str(2 * FPS),
            "-sc_threshold",
            "0",
            "-bf",
            "0",
            "-progress",
            "pipe:1",
            "-f",
            "rtsp",
            "-rtsp_transport",
            "tcp",
            "-muxdelay",
            "0.1",
            url,
        ]
    )
    return cmd


class CameraAPI:
    def __init__(self, client: httpx.Client, rtsp_port: int = 8554):
        self.rtsp_port = rtsp_port
        self.client = client
        self.renew_at = 0.0
        self.credentials = None

    def login(self, email: str, password: str, renew=False):
        self.credentials = None
        self.client.headers.pop("Authorization", None)
        data = (
            self.client.post("/api/auth/login", json={"email": email, "password": password})
            .raise_for_status()
            .json()
        )
        if "videos:manage" not in data["user"]["permissions"]:
            raise ValueError("Sign in as a RecallCam administrator to publish a camera stream.")
        self.renew_at = time.monotonic() + max(1, data["expires_in"] - 30)
        self.client.headers["Authorization"] = f"Bearer {data['access_token']}"

        if renew:
            self.credentials = (email, password)

    def cameras(self):
        items = []
        page = 1
        while True:
            data = (
                self.client.get("/api/cameras", params={"page": page, "page_size": 100})
                .raise_for_status()
                .json()
            )
            items.extend(data["items"])
            if len(items) >= data["total"] or not data["items"]:
                return items
            page += 1

    def publish(self, camera_id: str):
        if self.credentials and time.monotonic() >= self.renew_at:
            self.login(*self.credentials, renew=True)
        grant = self.client.post(f"/api/cameras/{camera_id}/publish").raise_for_status().json()
        # The one-time grant is scoped to one publisher. Never forward the account token.
        return f"rtsp://sim:{grant['password']}@127.0.0.1:{self.rtsp_port}/{grant['path']}"


class Simulation:
    """One publisher. Resume starts a new live session, leaving real downtime visible."""

    def __init__(self, camera, files):
        self.camera = camera
        self.files = files
        self.stop = Event()
        self.finished = False
        self.played = 0
        self.sources = []

    def run(self, api, report: Callable[[str], None]):
        report("Checking playlist…")
        if not self.sources:
            sources = []
            for path in self.files:
                if self.stop.is_set():
                    report("Stopped before streaming.")
                    return
                sources.append(probe(path))
            self.sources = sources
        first = self.sources[0]
        canvas = first.width + first.width % 2, first.height + first.height % 2
        total = sum(source.frames for source in self.sources)
        parts = remaining(self.sources, self.played)
        if not parts or self.stop.is_set():
            self.finished = not parts
            return
        report("Connecting to MediaMTX…")
        url = api.publish(self.camera["camera_id"])
        command = publisher_command(parts, canvas, any(s.audio for s in self.sources), url)
        start = self.played
        # Credentials in the RTSP URL are one-shot. Do not echo FFmpeg's command or stderr.
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as process:

            def progress():
                for line in process.stdout:
                    key, _, value = line.strip().partition("=")
                    if key == "out_time_us" and value.isdigit():
                        frames = round(int(value) * FPS / 1_000_000)
                        self.played = min(total, max(self.played, start + frames))
                        report(
                            f"Streaming via RTSP   ·   {self.played / FPS:.1f} of "
                            f"{total / FPS:.1f} seconds   ·   {self.camera['name']}"
                        )

            monitor = Thread(target=progress, daemon=True)
            monitor.start()
            while process.poll() is None:
                if self.stop.wait(0.2):
                    try:
                        process.stdin.write("q\n")
                        process.stdin.flush()
                        process.wait(timeout=5)
                    except (BrokenPipeError, subprocess.TimeoutExpired):
                        process.kill()
                        process.wait()
                    break
            monitor.join()
            if process.returncode:
                raise ValueError(
                    "RTSP failed. Check MediaMTX, the recorder, FFmpeg and the RTSP port."
                )
        self.finished = not self.stop.is_set() or self.played >= total
        if self.finished:
            report("Stream ended. Check the final clip in Camera archive. Processing is manual.")
        else:
            report("Stopped. Resume to continue from this position in a new live session.")


def launch(api: CameraAPI):
    # The publisher and CI remain usable on headless hosts without a Tk installation.
    from camera_simulator_ui import Simulator

    Simulator(api).mainloop()


def connect_camera(api, address, password, retain):
    api.login(address, password, retain)
    return api.cameras()


def explain(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 401:
            return "Check your credentials or reconnect to renew your session."
        if code == 409:
            return "Choose an active camera and reconnect."
        return f"RecallCam returned HTTP {code}. Check the camera and recorder services."
    if isinstance(exc, httpx.TransportError):
        return "Cannot reach RecallCam. Start the local server and try again."
    if isinstance(exc, (FileNotFoundError, subprocess.SubprocessError)):
        return "Check the video files and that FFmpeg and FFprobe are installed."
    if isinstance(exc, ValueError):
        return str(exc)[:200]
    return "Camera simulation interrupted. Check the files, disk space and server."


def local_port(name: str, fallback: int) -> int:
    """Read only the two published ports. Never source or evaluate the project .env."""
    value = os.environ.get(name)
    config = Path(__file__).resolve().parents[1] / ".env"
    if value is None and config.is_file():
        for line in config.read_text(encoding="utf-8").splitlines():
            key, _, setting = line.partition("=")
            if key.strip() == name:
                value = setting.split("#", 1)[0].strip().strip("\"'")
    return int(value) if value and value.isdecimal() and 1 <= int(value) <= 65535 else fallback


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=local_port("BACKEND_PORT", 8000),
        help="Local RecallCam backend port",
    )
    parser.add_argument(
        "--rtsp-port",
        type=int,
        default=local_port("RTSP_PORT", 8554),
        help="Local MediaMTX TCP port",
    )
    args = parser.parse_args()
    if not all(1 <= port <= 65535 for port in (args.port, args.rtsp_port)):
        parser.error("Use ports from 1 to 65535.")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=20
    ) as client:
        launch(CameraAPI(client, args.rtsp_port))


if __name__ == "__main__":
    main()
