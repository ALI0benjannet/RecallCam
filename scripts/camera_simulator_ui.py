"""RecallCam desktop controls. Only the main thread may update Tk widgets."""

import subprocess
import sys
import tkinter as tk
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from tkinter import filedialog, messagebox, ttk

from camera_simulator import FPS, MEDIA_INPUT, CameraAPI, Simulation, connect_camera, explain, probe

FOREST = "#163D32"
SAGE = "#EAF0E3"
PAPER = "#F5F6F2"
WHITE = "#FFFFFF"
INK = "#203831"
GREEN = "#246B54"
SUBTLE = "#586C62"
BORDER = "#D7E0D6"
ERROR = "#A73832"
MINT = "#C7D9CE"
FAMILY = {"darwin": "Helvetica Neue", "win32": "Segoe UI"}.get(sys.platform, "DejaVu Sans")
BODY = (FAMILY, -14)
SMALL = (FAMILY, -12)
BOLD = (FAMILY, -14, "bold")


def clock(frames):
    minutes, seconds = divmod(round(frames / FPS), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def text(parent, value, font=BODY, color=INK, **options):
    return tk.Label(
        parent,
        text=value,
        bg=parent["bg"],
        fg=color,
        font=font,
        anchor="w",
        justify="left",
        padx=0,
        pady=0,
        **options,
    )


def band(parent, bg=None, **options):
    return tk.Frame(parent, bg=bg or parent["bg"], **options)


def button(parent, label, command, style="Plain", **options):
    return ttk.Button(parent, text=label, command=command, style=style + ".TButton", **options)


def theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.option_add("*Font", BODY)
    root.option_add("*TCombobox*Listbox.background", WHITE)
    root.option_add("*TCombobox*Listbox.foreground", INK)
    root.option_add("*TCombobox*Listbox.selectBackground", SAGE)
    root.option_add("*TCombobox*Listbox.selectForeground", FOREST)
    style.configure(".", font=BODY, background=WHITE, foreground=INK, focuscolor=GREEN)
    root.skins = []
    for name, bg, hover, fg, edge in (
        ("Primary", GREEN, "#195640", WHITE, GREEN),
        ("Plain", WHITE, "#F2F6EF", INK, BORDER),
        ("Stop", "#AA433B", "#8D342D", WHITE, "#AA433B"),
        ("Rail", FOREST, "#245442", WHITE, "#53776A"),
    ):
        key = name + ".TButton"
        style.configure(
            key,
            background=bg,
            foreground=fg,
            bordercolor=edge,
            lightcolor=bg,
            darkcolor=bg,
            relief="flat",
            padding=(13, 9),
            font=BOLD,
            anchor="center",
            focuscolor=fg,
        )
        disabled = "#34594D" if name == "Rail" else "#ECF0EB"
        # Nine-slice surfaces retain ttk keyboard activation, focus and disabled states.
        if tk.TkVersion >= 9:

            def surface(fill, line):
                svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
                    f'<rect x="0.5" y="0.5" width="19" height="19" rx="7" '
                    f'fill="{fill}" stroke="{line}"/></svg>'
                )
                skin = tk.PhotoImage(data=svg, format="svg")
                root.skins.append(skin)
                return skin

            element = name + ".surface"
            style.element_create(
                element,
                "image",
                surface(bg, edge),
                ("disabled", surface(disabled, disabled)),
                ("active", surface(hover, edge)),
                ("focus", surface(bg, fg)),
                border=8,
                sticky="nsew",
            )
            style.layout(
                key,
                [
                    (
                        element,
                        {
                            "sticky": "nsew",
                            "children": [
                                (
                                    "Button.padding",
                                    {
                                        "sticky": "nsew",
                                        "children": [("Button.label", {"sticky": "nsew"})],
                                    },
                                )
                            ],
                        },
                    )
                ],
            )
            style.configure(key, padding=(9, 4))
        for setting in ("background", "lightcolor", "darkcolor"):
            style.map(key, **{setting: [("disabled", disabled), ("active", hover)]})
        style.map(
            key,
            foreground=[("disabled", "#738378")],
            bordercolor=[("disabled", disabled), ("focus", GREEN)],
        )
    style.configure(
        "Link.TButton",
        padding=(2, 2),
        font=SMALL,
        foreground=GREEN,
        background=WHITE,
        borderwidth=0,
        relief="flat",
    )
    style.map("Link.TButton", background=[("active", SAGE)])
    style.configure(
        "TEntry",
        padding=10,
        fieldbackground=WHITE,
        bordercolor=BORDER,
        lightcolor=WHITE,
        darkcolor=WHITE,
        insertcolor=INK,
    )
    style.map("TEntry", bordercolor=[("focus", GREEN)])
    style.configure(
        "TCombobox",
        padding=9,
        arrowsize=15,
        arrowcolor=GREEN,
        fieldbackground=WHITE,
        background=WHITE,
        bordercolor=BORDER,
        lightcolor=WHITE,
        darkcolor=WHITE,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", WHITE)],
        foreground=[("disabled", SUBTLE), ("readonly", INK)],
        selectbackground=[("readonly", WHITE)],
        selectforeground=[("readonly", INK)],
        bordercolor=[("focus", GREEN)],
    )
    style.configure("TCheckbutton", background=WHITE, foreground=SUBTLE, font=SMALL, padding=0)
    style.map(
        "TCheckbutton",
        background=[("active", WHITE)],
        indicatorbackground=[("selected", GREEN)],
        indicatorforeground=[("selected", WHITE)],
    )
    style.configure(
        "Treeview",
        rowheight=67,
        borderwidth=0,
        relief="flat",
        background=WHITE,
        fieldbackground=WHITE,
        foreground=INK,
        font=BODY,
    )
    style.map("Treeview", background=[("selected", SAGE)], foreground=[("selected", FOREST)])
    style.layout(
        "Horizontal.TProgressbar",
        [
            (
                "Horizontal.Progressbar.trough",
                {
                    "sticky": "nswe",
                    "children": [("Horizontal.Progressbar.pbar", {"side": "left", "sticky": "ns"})],
                },
            )
        ],
    )
    style.configure(
        "Horizontal.TProgressbar",
        troughcolor="#E2EADF",
        bordercolor="#E2EADF",
        background=GREEN,
        borderwidth=0,
        lightcolor=GREEN,
        darkcolor=GREEN,
        thickness=6,
    )


def inspect_file(path):
    """Keep only a small local thumbnail in memory. A missing preview never blocks replay."""
    source = probe(path)
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                *MEDIA_INPUT,
                "-i",
                str(path.resolve()),
                "-frames:v",
                "1",
                "-vf",
                "scale=80:46:force_original_aspect_ratio=decrease," "pad=80:46:(ow-iw)/2:(oh-ih)/2",
                "-f",
                "image2pipe",
                "-c:v",
                "ppm",
                "pipe:1",
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
        return source, result.stdout
    except (OSError, subprocess.SubprocessError):
        return source, None


class Simulator(tk.Tk):
    def __init__(self, api: CameraAPI):
        super().__init__()
        self.withdraw()
        self.title("RecallCam Simulator")
        self.configure(bg=PAPER)
        self.protocol("WM_DELETE_WINDOW", self.close)
        theme(self)
        self.api = api
        self.files = []
        self.cameras = []
        self.session = None
        self.busy = False
        self.closing = False
        self.messages = SimpleQueue()
        self.inspecting = False
        self.email = tk.StringVar()
        self.renew = tk.BooleanVar()
        self.renew.trace_add("write", self.forget)
        self.selected_id = None
        self.photos = {}
        self.durations = {}
        image = Path(__file__).with_name("recallcam-simulator.png")
        self.mark = tk.PhotoImage(file=image).subsample(2)
        self.iconphoto(True, self.mark)
        self.rail = band(self, FOREST, width=270)
        self.rail.pack(side="left", fill="y")
        self.rail.pack_propagate(False)
        brand = band(self.rail)
        brand.pack(fill="x", padx=24, pady=(25, 0))
        tk.Label(brand, image=self.mark, bg=FOREST).pack(side="left", padx=(0, 7))
        text(brand, "RecallCam.", (FAMILY, -23, "bold"), WHITE).pack(side="left")
        self.side = band(self.rail)
        self.side.pack(fill="both", expand=True, padx=26, pady=(32, 24))
        self.body = band(self, PAPER)
        self.body.pack(side="left", fill="both", expand=True)
        self.sign_in_page()
        self.after(100, self.poll)
        self.deiconify()

    def forget(self, *_):
        if not self.renew.get():
            self.api.credentials = None

    def screen(self, width, height):
        for frame in (self.side, self.body):
            for child in frame.winfo_children():
                child.destroy()
        self.minsize(width, height)
        x = max(0, (self.winfo_screenwidth() - width) // 2)
        y = max(28, (self.winfo_screenheight() - height) // 2 - 15)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def sign_in_page(self):
        self.unbind("<Command-o>" if sys.platform == "darwin" else "<Control-o>")
        self.screen(766, 522)
        text(self.side, "Camera\nsimulator", (FAMILY, -34, "bold"), WHITE).pack(
            fill="x", pady=(42, 13)
        )
        text(
            self.side,
            "Replay local videos as a live camera in RecallCam.",
            BODY,
            MINT,
            wraplength=207,
        ).pack(fill="x")
        text(self.side, "RTSP via MediaMTX", SMALL, MINT).pack(side="bottom", fill="x")
        form = band(self.body, WHITE)
        form.pack(fill="both", expand=True)
        sheet = band(form)
        sheet.place(relx=0.5, rely=0.5, relwidth=0.8, anchor="center")
        text(sheet, "Sign in", (FAMILY, -28, "bold")).pack(fill="x")
        text(sheet, "Use your RecallCam administrator account.", BODY, SUBTLE).pack(
            fill="x", pady=(6, 24)
        )
        text(sheet, "Email", BOLD).pack(fill="x")
        self.address = ttk.Entry(sheet, textvariable=self.email, font=BODY)
        self.address.pack(fill="x", pady=(7, 17))
        heading = band(sheet)
        heading.pack(fill="x")
        text(heading, "Password", BOLD).pack(side="left")
        self.secret = ttk.Entry(sheet, show="*", font=BODY)
        self.secret.pack(fill="x", pady=(7, 13))
        self.show = button(heading, "Show", self.toggle_password, width=6)
        self.show.pack(side="right")
        self.show.configure(style="Link.TButton")
        self.remember = ttk.Checkbutton(
            sheet, text="Keep me signed in while the simulator is open", variable=self.renew
        )
        self.remember.pack(anchor="w")
        self.submit = button(sheet, "Connect", self.sign_in, "Primary")
        self.submit.pack(fill="x", pady=(24, 0))
        self.feedback = text(sheet, "", SMALL, ERROR, wraplength=373, height=3)
        self.feedback.pack(fill="x", pady=(7, 0))
        self.address.bind("<Return>", lambda _: self.secret.focus_set())
        self.secret.bind("<Return>", lambda _: self.sign_in())
        self.after_idle((self.secret if self.email.get() else self.address).focus_set)

    def toggle_password(self):
        visible = bool(self.secret.cget("show"))
        self.secret.configure(show="" if visible else "*")
        self.show.configure(text="Hide" if visible else "Show")

    def sign_in(self):
        if self.busy:
            return
        email = self.email.get().strip()
        password = self.secret.get()
        if not email or not password:
            self.feedback.configure(text="Enter your email and password.")
            (self.address if not email else self.secret).focus_set()
            return
        self.secret.delete(0, tk.END)
        self.feedback.configure(text="")
        self.submit.configure(text="Connecting…")
        for widget in (self.submit, self.secret, self.address, self.show, self.remember):
            widget.state(["disabled"])
        retain = self.renew.get()
        self.background("login", lambda: connect_camera(self.api, email, password, retain))

    def sign_out(self):
        if self.busy or self.session:
            return
        self.api.client.headers.pop("Authorization", None)
        self.api.client.cookies.clear()
        self.api.credentials = None
        self.renew.set(False)
        self.files.clear()
        self.photos.clear()
        self.durations.clear()
        self.cameras.clear()
        self.selected_id = None
        self.sign_in_page()

    def workspace(self):
        self.screen(956, 636)
        text(self.side, "Camera simulator", (FAMILY, -21, "bold"), WHITE).pack(fill="x")
        text(self.side, "Destination camera", BOLD, WHITE).pack(fill="x", pady=(34, 9))
        self.target = ttk.Combobox(self.side, state="readonly", font=BODY)
        self.target.pack(fill="x")
        self.target.bind("<<ComboboxSelected>>", self.camera_changed)
        self.zone = text(self.side, "", SMALL, MINT, wraplength=210)
        self.zone.pack(fill="x", pady=(9, 13))
        self.reload = button(self.side, "Refresh cameras", self.refresh_cameras, "Rail")
        self.reload.pack(fill="x")
        button_area = band(self.side)
        button_area.pack(side="bottom", fill="x")
        self.logout = button(button_area, "Sign out", self.sign_out, "Rail")
        self.logout.pack(fill="x", pady=(12, 0))
        text(button_area, self.email.get(), SMALL, MINT, wraplength=210).pack(fill="x")
        band(button_area, "#426658", height=1).pack(fill="x", pady=(0, 16))
        text(button_area, "Processing is manual", BODY, WHITE).pack(fill="x", pady=(0, 16))
        text(button_area, "RTSP via MediaMTX", SMALL, MINT).pack(fill="x", pady=(0, 5))

        area = band(self.body)
        area.pack(fill="both", expand=True, padx=28, pady=(29, 23))
        head = band(area)
        head.pack(fill="x")
        text(head, "Playlist", (FAMILY, -28, "bold")).pack(side="left")
        self.add = button(head, "Add videos", self.add_files)
        self.add.pack(side="right")
        self.summary = text(area, "", BODY, SUBTLE)
        self.summary.pack(fill="x", pady=(5, 20))
        panel = band(area, WHITE, highlightthickness=1, highlightbackground=BORDER)
        panel.pack(fill="both", expand=True)
        self.empty = band(panel)
        self.empty.place(relx=0.5, rely=0.5, anchor="center")
        art = tk.Canvas(self.empty, bg=WHITE, width=86, height=62, highlightthickness=0)
        art.pack()
        art.create_rectangle(9, 4, 67, 43, fill=SAGE, outline=SAGE)
        art.create_rectangle(19, 13, 77, 53, fill=WHITE, outline=GREEN, width=2)
        art.create_polygon(42, 24, 42, 42, 56, 33, fill=GREEN)
        text(self.empty, "No videos yet", (FAMILY, -18, "bold")).pack(pady=(11, 6))
        text(self.empty, "Select one or more local files to get started.", BODY, SUBTLE).pack()
        self.list_area = band(panel)
        self.track = ttk.Treeview(
            self.list_area, columns=("name", "duration"), show="tree", selectmode="browse", height=3
        )
        self.track.column("#0", width=104, minwidth=104, stretch=False, anchor="center")
        self.track.column("name", width=230, minwidth=150)
        self.track.column("duration", width=80, anchor="e", stretch=False)
        scroll = ttk.Scrollbar(self.list_area, command=self.track.yview)

        def scroll_position(first, last):
            if float(first) > 0 or float(last) < 1:
                if not scroll.winfo_manager():
                    scroll.pack(side="right", fill="y", before=self.track)
            else:
                scroll.pack_forget()
            scroll.set(first, last)

        self.track.configure(yscrollcommand=scroll_position)
        self.track.pack(fill="both", expand=True)
        self.track.bind("<<TreeviewSelect>>", lambda _: self.refresh())
        self.track.bind("<Delete>", lambda _: self.edit("Remove"))
        self.track.bind("<BackSpace>", lambda _: self.edit("Remove"))
        self.controls = band(panel)
        self.edits = {}
        for key in ("Up", "Down", "Remove"):
            self.edits[key] = button(
                self.controls,
                {"Up": "Move up", "Down": "Move down"}.get(key, key),
                lambda k=key: self.edit(k),
            )
            self.edits[key].pack(side="right" if key == "Remove" else "left", padx=(0, 6))
        self.status = text(area, "", BODY, SUBTLE, wraplength=605, height=2)
        self.status.pack(fill="x", pady=(12, 4))
        self.meter = ttk.Progressbar(area, maximum=1, style="Horizontal.TProgressbar")
        self.meter.pack(fill="x", pady=(0, 18), ipady=0)
        bar = band(area)
        bar.pack(fill="x")
        self.timer = text(bar, "00:00", BOLD)
        self.timer.pack(side="left")
        self.go = button(bar, "Start camera", self.toggle, "Primary", width=16)
        self.go.pack(side="right")
        self.end = button(bar, "End session", self.discard)
        self.end.pack(side="right", padx=10)
        self.set_cameras(self.cameras)
        self.bind(
            "<Command-o>" if sys.platform == "darwin" else "<Control-o>", lambda _: self.add_files()
        )

    def set_cameras(self, choices):
        self.cameras = choices
        self.target.configure(values=[camera["name"] for camera in choices])
        if choices:
            self.target.current(
                next((i for i, c in enumerate(choices) if c["camera_id"] == self.selected_id), 0)
            )
            self.camera_changed()
        else:
            self.target.set("No active cameras")
            self.zone.configure(text="")
            self.notice("Create a camera in RecallCam, then refresh the camera list.")
        self.refresh()

    def camera_changed(self, *_):
        camera = self.cameras[self.target.current()]
        self.selected_id = camera["camera_id"]
        self.zone.configure(text=camera["timezone"])
        self.notice(
            "Ready to stream." if self.files else "Choose videos to stream in playlist order."
        )

    def refresh_cameras(self):
        if not self.busy and not self.session:
            self.notice("Refreshing cameras…")
            self.background("cameras", self.api.cameras)
            self.refresh()

    def notice(self, message, error=False):
        self.status.configure(text=message, fg=ERROR if error else SUBTLE)

    def refresh(self):
        locked = bool(self.busy or self.session)
        self.target.configure(state="readonly" if self.cameras and not locked else "disabled")
        for control in (self.add, self.reload, self.logout):
            control.state(["disabled" if locked else "!disabled"])
        choice = self.track.selection()
        index = self.track.index(choice[0]) if choice else -1
        for label, control in self.edits.items():
            disabled = (
                locked
                or index < 0
                or (label == "Up" and not index)
                or (label == "Down" and index == len(self.files) - 1)
            )
            control.state(["disabled" if disabled else "!disabled"])
        if self.busy and self.session:
            stopping = self.session.stop.is_set()
            self.go.configure(text="Stopping…" if stopping else "Stop", style="Stop.TButton")
            self.go.state(["disabled" if stopping else "!disabled"])
        else:
            self.go.configure(
                text="Resume stream" if self.session else "Start camera", style="Primary.TButton"
            )
            self.go.state(
                ["!disabled" if self.cameras and self.files and not self.busy else "disabled"]
            )
        if self.session and not self.busy:
            self.end.pack(side="right", padx=10)
        else:
            self.end.pack_forget()

    def add_files(self):
        if self.busy or self.session:
            return
        files = filedialog.askopenfilenames(
            parent=self,
            title="Add videos",
            filetypes=[
                ("Videos", "*.mp4 *.m4v *.mov *.mkv *.avi *.webm *.mpg *.mpeg"),
                ("All files", "*"),
            ],
        )
        if files:
            self.files.extend(sorted(Path(path) for path in files))
            self.render_files(len(self.files) - 1)

    def edit(self, action):
        if self.busy or self.session or not self.track.selection():
            return
        i = self.track.index(self.track.selection()[0])
        if action == "Remove":
            removed = self.files.pop(i)
            if removed not in self.files:
                self.photos.pop(removed, None)
                self.durations.pop(removed, None)
            i = min(i, len(self.files) - 1)
        else:
            j = i + (1 if action == "Down" else -1)
            if 0 <= j < len(self.files):
                self.files[i], self.files[j] = self.files[j], self.files[i]
                i = j
        self.render_files(i)

    def render_files(self, selection):
        self.track.delete(*self.track.get_children())
        self.meter.configure(value=0)
        self.timer.configure(text="00:00")
        if self.files:
            self.empty.place_forget()
            self.controls.pack(side="bottom", fill="x", padx=12, pady=12)
            self.list_area.pack(fill="both", expand=True)
            for i, path in enumerate(self.files):
                self.track.insert("", tk.END, iid=str(i), values=(path.name, ""), image="")
                self.update_row(i)
            self.track.selection_set(str(selection))
            self.track.see(str(selection))
            self.track.focus_set()
            self.notice("Ready to stream." if self.cameras else "Choose an active camera first.")
        else:
            self.controls.pack_forget()
            self.list_area.pack_forget()
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
            self.notice("Choose videos to stream in playlist order.")
        self.update_count()
        self.refresh()
        self.inspect_next()

    def inspect_next(self):
        if self.inspecting:
            return
        path = next((p for p in self.files if p not in self.durations), None)
        if not path:
            return
        self.inspecting = True

        def scan():
            try:
                detail = inspect_file(path)
            except Exception:
                detail = (None, None)
            self.messages.put(("preview", (path, detail)))

        Thread(target=scan, daemon=True).start()

    def update_row(self, index):
        path = self.files[index]
        duration = self.durations.get(path)
        value = (
            clock(duration)
            if duration
            else ("Check file" if path in self.durations else "Reading…")
        )
        self.track.item(
            str(index),
            values=(f"{index+1:02d}    {path.name}", value),
            image=self.photos.get(path, ""),
        )

    def update_count(self):
        count = len(self.files)
        summary = f"{count} video" + ("" if count == 1 else "s")
        if count and all(self.durations.get(path) for path in self.files):
            summary += "   ·   " + clock(sum(self.durations[path] for path in self.files))
        self.summary.configure(
            text=(
                summary + "   ·   Plays once in order"
                if count
                else "Files play once in the order shown."
            )
        )

    def toggle(self):
        if self.busy and self.session:
            self.stop()
        else:
            self.start()

    def start(self):
        if self.busy or not self.cameras or not self.files:
            return
        if not self.session:
            self.session = Simulation(self.cameras[self.target.current()], self.files.copy())
        self.session.stop.clear()
        self.notice("Checking playlist…")
        self.background(
            "stream",
            lambda: self.session.run(self.api, lambda msg: self.messages.put(("progress", msg))),
        )
        self.refresh()

    def stop(self):
        self.session.stop.set()
        self.notice("Stopping the stream and closing the final clip…")
        self.refresh()

    def discard(self):
        if messagebox.askyesno(
            "End this simulation?",
            "Reset playback? Stored recordings will stay in RecallCam.",
            parent=self,
        ):
            self.session = None
            self.render_files(0)

    def background(self, kind, action):
        self.busy = True

        def task():
            try:
                self.messages.put((kind, action()))
            except Exception as exc:
                self.messages.put(("error", explain(exc)))

        Thread(target=task, daemon=True).start()

    def update_progress(self):
        played = self.session.played
        total = sum(s.frames for s in self.session.sources)
        self.meter.configure(value=played / max(total, 1))
        self.timer.configure(text=clock(played) + " / " + clock(total))
        for i, source in enumerate(self.session.sources):
            if played < source.frames:
                if self.track.selection() != (str(i),):
                    self.track.selection_set(str(i))
                    self.track.see(str(i))
                break
            played -= source.frames

    def poll(self):
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except Empty:
                break
            if kind == "preview":
                self.inspecting = False
                path, (source, pixels) = value
                if path in self.files:
                    self.durations[path] = source.frames if source else None
                    if pixels:
                        try:
                            self.photos[path] = tk.PhotoImage(data=pixels, format="ppm")
                        except tk.TclError:
                            pass
                    for i, entry in enumerate(self.files):
                        if path == entry:
                            self.update_row(i)
                    self.update_count()
                self.inspect_next()
                continue
            if kind == "progress":
                if not self.session.stop.is_set():
                    self.notice(value)
                self.update_progress()
                continue
            self.busy = False
            if self.closing:
                self.destroy()
                return
            if kind == "error":
                if self.submit.winfo_exists():
                    self.feedback.configure(text=value)
                    self.submit.configure(text="Connect")
                    for field in (self.submit, self.address, self.secret, self.show, self.remember):
                        field.state(["!disabled"])
                    self.secret.focus_set()
                    continue
                self.notice(value, error=True)
                if self.session and not self.session.played:
                    self.session = None
            elif kind == "login":
                self.cameras = value
                self.workspace()
            elif kind == "cameras":
                self.set_cameras(value)
            elif self.session.finished:
                total = sum(s.frames for s in self.session.sources)
                self.meter.configure(value=1)
                self.timer.configure(text=clock(total) + " / " + clock(total))
                self.notice("Stream ended. Check the last clip in Camera archive.")
                self.session = None
            else:
                self.notice("Stopped. Resume to continue from this position.")
            self.refresh()
        self.after(100, self.poll)

    def close(self):
        if self.busy:
            if self.session and not messagebox.askyesno(
                "Stop streaming and close?",
                "The recorder will close the current clip.",
                parent=self,
            ):
                return
            self.closing = True
            if self.session:
                self.stop()
            return
        if self.session:
            self.discard()
            if self.session:
                return
        self.destroy()
