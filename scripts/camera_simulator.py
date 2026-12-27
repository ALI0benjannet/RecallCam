"""Local P16 camera simulator. Run with python scripts/camera_simulator.py."""

import argparse
import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

FPS = 25
CLIP_SECONDS = 120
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


def batches(sources: list[Source], seconds: int = CLIP_SECONDS):
    """Fill the current clip across file boundaries, on one integer frame clock."""
    size = seconds * FPS
    parts = []
    filled = 0
    for source in sources:
        offset = 0
        while offset < source.frames:
            count = min(source.frames - offset, size - filled)
            parts.append((source, offset, count))
            offset += count
            filled += count
            if filled == size:
                yield parts
                parts, filled = [], 0
    if parts:
        yield parts


def encode(parts, canvas: tuple[int, int], audio: bool, path: Path, stop: Event):
    """Generate independently seekable MP4s, including mixed-resolution joins."""
    width, height = canvas
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_complex_threads", "2"]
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
    cmd.extend(["-filter_complex", ";".join(filters), "-map", "[v]"])
    if audio:
        cmd.extend(["-map", "[a]", "-c:a", "aac"])
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-g",
            str(2 * FPS),
            "-movflags",
            "+faststart",
            str(path),
        ]
    )
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        while proc.poll() is None:
            if stop.wait(0.2):
                proc.kill()
                proc.wait()
                return
        if proc.returncode:
            raise ValueError(
                f"FFmpeg failed near {parts[0][0].path.name}. Check the file and libx264."
            )
    if probe(path).frames != sum(count for _, _, count in parts):
        raise ValueError("Clip duration differs from the playlist. Check the source timestamps.")


class CameraAPI:
    def __init__(self, client: httpx.Client):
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
            raise ValueError("Sign in as a RecallCam administrator to upload recordings.")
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

    def send(self, clip):
        if self.credentials and time.monotonic() >= self.renew_at:
            credentials = self.credentials
            self.login(*credentials, renew=True)
        # A lost registration response needs reconciliation before repeating the POST.
        if clip.registration_uncertain:
            result = (
                self.client.get(
                    "/api/videos",
                    params={
                        "camera_id": clip.metadata["camera_id"],
                        "search": clip.path.name,
                    },
                )
                .raise_for_status()
                .json()
            )
            matches = [row for row in result["items"] if row["original_filename"] == clip.path.name]
            if len(matches) != 1:
                raise ValueError(
                    "Registration was interrupted. Check the library before restarting."
                )
            clip.video_id = matches[0]["video_id"]
            clip.registration_uncertain = False
        if not clip.video_id:
            clip.registration_uncertain = True
            try:
                draft = (
                    self.client.post("/api/videos", json=clip.metadata).raise_for_status().json()
                )
                clip.video_id = draft["video_id"]
            except httpx.HTTPStatusError as error:
                if error.response.status_code < 500:
                    clip.registration_uncertain = False
                raise
            clip.registration_uncertain = False
        else:
            # A timed-out PUT may already have committed. Never register a replacement.
            existing = self.client.get(f"/api/videos/{clip.video_id}").raise_for_status().json()
            if (
                existing["camera_id"] != clip.metadata["camera_id"]
                or existing["original_filename"] != clip.path.name
                or existing["expected_byte_size"] != clip.metadata["expected_byte_size"]
            ):
                raise ValueError("The pending recording no longer matches this clip.")
            if existing["upload_state"] == "ready":
                return
        with clip.path.open("rb") as stream:
            result = (
                self.client.put(
                    f"/api/videos/{clip.video_id}/content",
                    content=stream,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(clip.metadata["expected_byte_size"]),
                    },
                    timeout=180,
                )
                .raise_for_status()
                .json()
            )
        if result["upload_state"] != "ready" or result["video_id"] != clip.video_id:
            raise ValueError("Storage has not confirmed this clip.")


@dataclass
class Clip:
    path: Path
    metadata: dict
    video_id: str | None = None
    registration_uncertain: bool = False


class Simulation:
    """One virtual camera, a bounded local buffer and a single ordered uploader."""

    def __init__(self, camera, files, seconds=CLIP_SECONDS):
        self.camera = camera
        if not files or seconds <= 0:
            raise ValueError("Select footage and a positive clip duration.")
        self.files = files
        self.seconds = seconds
        self.stop = Event()
        self.saved = 0
        self.finished = False
        self.pending = None
        self.started = None
        self.folder = None
        self.sources = []
        self.session_id = uuid4().hex
        self.origin = None

    def discard(self):
        if self.folder and self.folder.exists():
            for path in self.folder.glob(f"sim-{self.session_id}-*.mp4"):
                path.unlink()
            self.folder.rmdir()

    def run(self, api, report: Callable[[str], None]):
        report("Checking playlist…")
        if not self.sources:
            sources = []
            for path in self.files:
                if self.stop.is_set():
                    report("Stopped before recording.")
                    self.sources = []
                    return
                sources.append(probe(path))
            self.sources = sources
        first = self.sources[0]
        canvas = first.width + first.width % 2, first.height + first.height % 2
        audio = any(source.audio for source in self.sources)
        zone = ZoneInfo(self.camera["timezone"])
        total_frames = sum(source.frames for source in self.sources)
        clip_frames = self.seconds * FPS
        total = (total_frames + clip_frames - 1) // clip_frames
        if self.started is None:
            self.folder = Path(tempfile.mkdtemp(prefix="recallcam-camera-"))
            self.started = datetime.now(UTC)
            self.origin = time.monotonic()
        # Encode only one clip ahead. While the previous clip uploads, the next can
        # already be recording. Keep all session state changes on the calling thread.
        plan = list(batches(self.sources, self.seconds))
        with ThreadPoolExecutor(max_workers=1) as pool:

            def prepare(index):
                path = self.folder / f"sim-{self.session_id}-{index+1:05d}.mp4"
                encode(plan[index], canvas, audio, path, self.stop)
                if self.stop.is_set():
                    path.unlink(missing_ok=True)
                    return None
                start = (self.started + timedelta(seconds=index * self.seconds)).astimezone(zone)
                return Clip(
                    path,
                    {
                        "camera_id": self.camera["camera_id"],
                        "recording_start": start.isoformat(),
                        "original_filename": path.name,
                        "expected_byte_size": path.stat().st_size,
                        "title": f"Simulated · {self.camera['name']} · {start:%Y-%m-%d %H:%M:%S}"[
                            :200
                        ],
                        "description": "Simulator replay time, not original capture time.",
                    },
                )

            upcoming = None
            try:
                while self.saved < total and not self.stop.is_set():
                    number = self.saved + 1
                    if self.pending is None:
                        report(f"Preparing clip {number} of {total}   ·   {self.saved} stored")
                        self.pending = upcoming.result() if upcoming else prepare(self.saved)
                    if self.stop.is_set() or self.pending is None:
                        break
                    end = min(number * self.seconds, total_frames / FPS)
                    while (left := self.origin + end - time.monotonic()) > 0:
                        report(
                            f"Clip {number} of {total}   ·   Upload in {int(left+0.999)}s"
                            f"   ·   {self.saved} stored"
                        )
                        if self.stop.wait(min(left, 1)):
                            break
                    if self.stop.is_set():
                        break
                    if number < total:
                        upcoming = pool.submit(prepare, number)
                    report(f"Uploading clip {number} of {total}   ·   {self.saved} stored")
                    self._upload(api, self.pending, report)
                    self.saved += 1
                    path = self.pending.path
                    self.pending = None
                    path.unlink()
            finally:
                # Stop a speculative encode immediately if its preceding upload fails.
                if self.saved < total:
                    self.stop.set()
        if self.saved == total:
            self.discard()
            self.finished = True
            report(f"Finished   ·   {total} clips stored on {self.camera['name']}")
        else:
            report(f"Stopped   ·   {self.saved} of {total} clips stored")

    def _upload(self, api, clip, report):
        for attempt in range(4):
            try:
                api.send(clip)
                break
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (
                    408,
                    409,
                    429,
                    500,
                    502,
                    503,
                    504,
                ):
                    raise
                if attempt == 3 or self.stop.is_set():
                    raise
                delay = 2 ** (attempt + 1)
                report(f"Upload interrupted. Retrying in {delay} seconds…")
                if self.stop.wait(delay):
                    raise


def launch(api: CameraAPI):
    # Keep Tk on the desktop only. The headless checks exercise the same simulation and HTTP code.
    import tkinter as tk
    from queue import Empty, SimpleQueue
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("RecallCam · Camera simulator")
    root.minsize(660, 510)
    style = ttk.Style()
    style.theme_use("clam")
    style.configure(".", background="#F5F6F2", foreground="#203831", font=("Segoe UI", 11))
    style.configure("TButton", padding=(10, 7), background="white", bordercolor="#E2E8DF")
    style.configure("Primary.TButton", background="#246B54", foreground="white")
    style.map(
        "Primary.TButton",
        background=[("disabled", "#E2E8DF"), ("active", "#163D32")],
        foreground=[("disabled", "#64736B")],
    )
    style.configure("TEntry", padding=7, fieldbackground="white")
    style.configure("TCombobox", padding=7)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    form = ttk.Frame(root, padding=24)
    form.grid(sticky="nsew")
    form.columnconfigure(0, weight=1)
    form.rowconfigure(6, weight=1)
    ttk.Label(form, text="Camera simulator", font=("Segoe UI", 20, "bold")).grid(row=0, sticky="w")
    ttk.Label(
        form, text=f"{api.client.base_url}    ·    2-minute uploads    ·    Manual processing"
    ).grid(row=1, sticky="w", pady=(4, 16))

    account = ttk.Frame(form)
    account.grid(row=2, sticky="ew")
    for column, label in enumerate(["Administrator email", "Password"]):
        account.columnconfigure(column, weight=1)
        ttk.Label(account, text=label).grid(row=0, column=column, sticky="w")
    email = ttk.Entry(account, width=24)
    password = ttk.Entry(account, show="*", width=20)
    email.grid(row=1, column=0, sticky="ew", padx=(0, 8))
    password.grid(row=1, column=1, sticky="ew", padx=(0, 8))
    renew = tk.BooleanVar(value=False)
    remember = ttk.Checkbutton(
        account, text="Keep password in memory to renew long sessions", variable=renew
    )
    remember.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
    ttk.Label(form, text="Destination camera").grid(row=3, sticky="w", pady=(16, 4))
    target = ttk.Combobox(form, state="disabled")
    target.grid(row=4, sticky="ew")
    bar = ttk.Frame(form)
    bar.grid(row=5, sticky="ew", pady=(22, 8))
    ttk.Label(bar, text="Playlist", font=("Segoe UI", 13, "bold")).pack(side="left")
    playlist = tk.Listbox(
        form,
        height=7,
        activestyle="dotbox",
        exportselection=False,
        bg="white",
        fg="#203831",
        selectbackground="#DDEBCE",
        selectforeground="#163D32",
        font=("Segoe UI", 11),
        borderwidth=0,
        highlightthickness=1,
        highlightbackground="#E2E8DF",
    )
    playlist.grid(row=6, sticky="nsew")
    scroll = ttk.Scrollbar(form, command=playlist.yview)
    scroll.grid(row=6, column=1, sticky="ns")
    playlist.configure(yscrollcommand=scroll.set)
    ttk.Label(
        form, text="Files play once, in order. The final short clip uploads at the end."
    ).grid(row=7, sticky="w", pady=(8, 16))
    status = tk.StringVar(value="Connect to load active cameras.")
    ttk.Label(form, textvariable=status, wraplength=560).grid(row=8, sticky="w")
    actions = ttk.Frame(form)
    actions.grid(row=9, sticky="ew", pady=(16, 0))
    files = []
    cameras = []
    messages = SimpleQueue()
    session = None
    busy = False

    def refresh():
        connect.configure(state="disabled" if busy else "normal")
        for field in (email, password, remember):
            field.configure(state="disabled" if busy else "normal")
        target.configure(state="readonly" if cameras and not busy and not session else "disabled")
        for button in edits:
            button.configure(state="disabled" if busy or session else "normal")
        start.configure(
            text="Resume uploads" if session else "Start camera",
            state="normal" if not busy and cameras and files else "disabled",
        )
        stop.configure(state="normal" if busy and session else "disabled")
        reset.configure(state="normal" if session and not busy else "disabled")

    def edit(action):
        if action == "Add videos":
            paths = filedialog.askopenfilenames(
                title="Choose footage",
                filetypes=[
                    ("Videos", "*.mp4 *.m4v *.mov *.mkv *.avi *.webm *.mpg *.mpeg"),
                    ("All files", "*"),
                ],
            )
            files.extend(sorted(Path(p) for p in paths))
            index = len(files) - 1
        elif playlist.curselection():
            index = playlist.curselection()[0]
            if action == "Remove":
                files.pop(index)
            else:
                new = index + (1 if action == "Down" else -1)
                if 0 <= new < len(files):
                    files[index], files[new] = files[new], files[index]
                    index = new
        else:
            return
        playlist.delete(0, tk.END)
        for i, path in enumerate(files, 1):
            playlist.insert(tk.END, f"  {i:02d}     {path.name}")
        if files:
            index = min(index, len(files) - 1)
            playlist.selection_set(index)
            playlist.see(index)
        refresh()

    def work(action):
        nonlocal busy
        busy = True
        refresh()

        def task():
            try:
                result = action()
                messages.put(("done", result))
            except Exception as exc:
                messages.put(("error", explain(exc)))

        Thread(target=task, daemon=True).start()

    def sign_in():
        address, secret = email.get().strip(), password.get()
        password.delete(0, tk.END)
        status.set("Connecting…")
        cameras.clear()
        target.set("")
        retain = renew.get()
        work(lambda: connect_camera(api, address, secret, retain))

    def clear_renewal():
        if not renew.get():
            api.credentials = None

    remember.configure(command=clear_renewal)

    def begin():
        nonlocal session
        if target.current() < 0:
            status.set("Choose a camera first.")
            return
        if session is None:
            session = Simulation(cameras[target.current()], files.copy())
        session.stop.clear()
        work(lambda: session.run(api, lambda message: messages.put(("status", message))))

    def halt():
        session.stop.set()
        stop.configure(state="disabled")
        status.set("Stopping after any upload in progress…")

    def discard():
        nonlocal session
        if session and session.folder and session.folder.exists():
            if not messagebox.askyesno(
                "End this simulation?",
                "Discard local clips and reset the clock? Stored recordings stay in RecallCam.",
            ):
                return
            session.discard()
        session = None
        status.set("Ready to start a new simulation.")
        refresh()

    def poll():
        nonlocal busy, session, cameras
        while True:
            try:
                kind, value = messages.get_nowait()
            except Empty:
                break
            if kind == "status":
                status.set(value)
                continue
            busy = False
            if kind == "error":
                status.set(value)
            elif value is not None:
                cameras = value
                target.configure(values=[f"{c['name']}   ·   {c['timezone']}" for c in cameras])
                if cameras:
                    target.current(
                        next(
                            (
                                n
                                for n, c in enumerate(cameras)
                                if session and c["camera_id"] == session.camera["camera_id"]
                            ),
                            0,
                        )
                    )
                if session and session.camera not in cameras:
                    cameras = []
                    target.set("")
                    status.set(
                        "The selected camera changed. Check its settings and end this session."
                    )
                else:
                    status.set(
                        "Connected. Choose a camera and add videos."
                        if cameras
                        else "Create an active camera first."
                    )
            elif session and session.finished:
                session = None
            refresh()
        root.after(150, poll)

    def close():
        if busy:
            if session:
                halt()
            return
        if session:
            discard()
            if session:
                return
        root.destroy()

    connect = ttk.Button(account, text="Connect", command=sign_in)
    connect.grid(row=1, column=2)
    edits = []
    for name in ("Add videos", "Up", "Down", "Remove"):
        btn = ttk.Button(
            bar, text=name, width=11 if name == "Add videos" else 7, command=lambda a=name: edit(a)
        )
        btn.pack(side="left", padx=(10, 0))
        edits.append(btn)
    start = ttk.Button(actions, text="Start camera", style="Primary.TButton", command=begin)
    start.pack(side="right")
    stop = ttk.Button(actions, text="Stop", command=halt)
    stop.pack(side="right", padx=8)
    reset = ttk.Button(actions, text="End session", command=discard)
    reset.pack(side="left")
    password.bind("<Return>", lambda _: sign_in() if not busy else None)
    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    email.focus_set()
    poll()
    root.mainloop()


def connect_camera(api, address, password, retain):
    api.login(address, password, retain)
    return api.cameras()


def explain(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 401:
            return "Check your credentials or reconnect to renew your session."
        if code == 413:
            return "Clip exceeds the server's upload limit."
        return f"RecallCam returned HTTP {code}. Check the recording library and reconnect."
    if isinstance(exc, httpx.TransportError):
        return "Cannot reach RecallCam. Check the backend connection and try again."
    if isinstance(exc, (FileNotFoundError, subprocess.SubprocessError)):
        return "Check the video files and that FFmpeg and FFprobe are installed."
    if isinstance(exc, ValueError):
        return str(exc)[:200]
    return "Camera simulation interrupted. Check the files, disk space and server."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="Local RecallCam backend port")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Use a backend port from 1 to 65535.")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=20
    ) as client:
        launch(CameraAPI(client))


if __name__ == "__main__":
    main()
