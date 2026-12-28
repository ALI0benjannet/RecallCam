# Camera upload simulator (P16)

Run one simulated camera per desktop window. Each sends clips from a local playlist
to the existing [recording API](Recording_Library.md) at playback speed. Use this
for testing capture and storage before connecting a live RTSP recorder. **Process**
is a separate administrator action. Each uploaded MP4 is an individual recording.

## Start

1. Start the existing [local stack](../README.md) and create an active camera.
2. On the desktop with the files, use Python 3.11+ with Tk, FFmpeg with libx264, and
   FFprobe on PATH. Use the project environment or install the desktop dependencies
   below in a virtual environment. Tk is supplied by the Python distribution or the OS
   (e.g. python3-tk on Debian). The simulator runs on the host so the file picker has
   direct access to local files.
3. From the repository root run the following commands.

```sh
python -m pip install httpx==0.28.1 tzdata
python scripts/camera_simulator.py
```

The target is the local FastAPI port on 127.0.0.1. For a custom BACKEND_PORT use
`python scripts/camera_simulator.py --port 8001` with the corresponding port.
Sign in with your RecallCam administrator account and click **Connect**. Choose a
camera, click **Add videos** and select one or several local files. Each selection
is sorted by filename. Use **Up**, **Down** and **Remove** to set the replay order.
Click **Start camera**. Keep the window open and the computer awake until it finishes.

For another camera, launch a second instance. Select footage from a single viewpoint
per playlist. Files play once, back to back. Original dates and gaps between files are
ignored. Use a dedicated test camera if you need to distinguish simulated footage.
The normal recording permissions, deletion and retention policies apply.

## Camera archive in the web app

Open **Workspace → Camera archive** (`/archive`) beneath **Recording library**.
The first ready clip appears after upload on the next refresh (every 30 seconds).
Search by camera name or choose a date in the camera's saved timezone. Select
**View day** for playback. The timeline shows recorded intervals in green. Seek by
camera time or choose a clip for finer seeking in the player. Contiguous clips play
in sequence. Playback stops at a gap so you can choose the next recording.

The daily view groups separate MP4s without merging files or filling missing time.
Recorded duration counts overlapping footage once. The index count reflects the
latest job per clip. Administrators can select **Open recording** to process a clip
manually. There is no day-level processing job.

## Timing and storage

The first frame starts at the simulation's current time after the playlist check.
The simulator computes each subsequent start from elapsed media time and sends the
UTC offset for the selected camera's timezone. Capture times stay fixed when uploads
are slow. The title starts with **Simulated** and the description explains the replay
clock. Two five-minute files produce five two-minute recordings, including one that
joins the last minute of file one and first minute of file two. A single five-minute
file produces two two-minute uploads and one minute of remaining footage. Uploads
start at or after each clip's scheduled end, including the short tail.

FFmpeg creates standalone H.264 MP4s at 25 fps with a two-second maximum GOP and
fast-start metadata. It fits the video into the first file's even-sized canvas,
padding as needed. Playlists with audio use stereo AAC with silence for silent
sections. Simulated footage is re-encoded. Source files stay local. Supported local
containers include MP4/MOV, MKV/WebM, AVI and MPEG program streams. Frames are
rounded to the nearest 40 ms. If the generated video duration disagrees with the
planned clip, the simulator stops for review. Encoding must keep up with real time
to meet the cadence.

Clip registration uses POST /api/videos followed by a streamed PUT to the recording's
content endpoint. A single local encoder prepares at most one clip ahead of the
ordered uploader. Confirmed clips are removed from the temporary folder. An interrupted
transfer retries with the same recording ID after checking storage state. An uncertain
registration is looked up by its unique filename and camera. If the response cannot
be matched safely, check the Camera archive and any incomplete drafts in Recording library before starting over.

**Stop** interrupts preparation or the countdown and lets an in-flight transfer
finish. **Resume uploads** continues the same playlist clock, catching up on delayed
uploads in order. Reconnect after a session expires, or opt into in-memory password
retention for automatic sign-in during long runs. Credentials stay in this process.
**End session** discards local buffered clips. An unexpected process exit loses
resume state and can leave temporary MP4s or a pending recording. Check the Library
and your system temporary folder before replaying a playlist.

## Verification and scope

Run `python -m pytest -q tests/test_camera_simulator.py` with the development
dependencies for generated MP4 joins, time offsets, permission checks, resume and
lost upload acknowledgements. The HTTP target is mocked. Run `tests/test_camera_archive.py` against
the disposable test database and `npm test` in `front` for grouping and timeline tests.

The simulator registers finished files over HTTP. The Stage 2
[streaming requirement](RecallCam_Cahier_des_Charges.md#32-stage-2--weeks-8-to-10-advanced)
still requires a MediaMTX RTSP source, continuous ingestion and a bounded delay to
searchable results. A two-minute clip is an archive unit. Waiting for a complete clip
before analysis can exceed the separate 30-second standing-query target in M7.

Seven focused simulator tests passed, including real FFmpeg output against a
mock backend with a controlled clock. A local offline check encoded a pair of
five-minute G419 and G421 MEVID samples into five 120-second MP4s of 3,000
frames each. The full isolated `python scripts/check.py` passed (1,788 Python
tests passed, 3 skipped, 13 frontend tests, schema, build and cleanup).
Archive verification used synthetic PostgreSQL rows for a local midnight, a
23-hour day, filtering, permissions, pagination and separation of manual uploads.
Frontend timeline tests cover gaps, overlaps and clip-relative seeking. Local HTTP
checks returned 200 for the page, verified the navigation and viewer resources and
returned 401 for signed-out archive requests. Interactive playback, desktop
acceptance and real server uploads from this tool are pending.
