# RTSP camera simulator (P16)

The desktop playlist runs as a live camera. FFmpeg publishes H.264 and optional AAC
over RTSP/TCP to MediaMTX. RecallCam stores individual recordings in **Camera archive**.
**Processing stays manual.** Start it explicitly from a recording when needed.

## Start

1. Start the [local stack](../README.md) with `docker compose up -d --build`. On a
   running development stack with source mounts, use
   `docker compose up -d --build recorder mediamtx` and ensure the backend has
   reloaded the new camera route. Check `docker compose ps recorder mediamtx`.
   Create an active camera in the web app.
2. On the desktop with the files, use Python 3.11+ with Tk, FFmpeg with libx264, and
   FFprobe on PATH. Use the project environment or install the desktop dependencies
   below in a virtual environment. Tk is supplied by the Python distribution or the OS
   (e.g. python3-tk on Debian). The simulator runs on the host so the file picker has
   direct access to local files.
3. From the repository root run the following commands.

```sh
python -m pip install httpx==0.28.1
python scripts/camera_simulator.py
```

The target is the local FastAPI port on 127.0.0.1. For a custom BACKEND_PORT use
`python scripts/camera_simulator.py --port 8001` with the corresponding port.
For a different loopback RTSP port, set `RTSP_PORT` in the root environment, recreate
`mediamtx` and pass the same port via `--rtsp-port` to the simulator.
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
The first ready clip appears after storage on the next refresh (every 30 seconds).
Search by camera name or choose a date in the camera's saved timezone. Select
**View day** for playback. The timeline shows recorded intervals in green. Seek by
camera time or choose a clip for finer seeking in the player. Contiguous clips play
in sequence. Playback stops at a gap so you can choose the next recording.

The daily view groups separate MP4s without merging files or filling missing time.
Recorded duration counts overlapping footage once. The index count reflects the
latest job per clip. Administrators can select **Open recording** to process a clip
manually. There is no day-level processing job.

## Timing and storage

- **Start camera** checks the local playlist with FFprobe. The desktop uses the
  existing HTTP sign-in, camera list and `POST /api/cameras/{camera_id}/publish`
  for control. The administrator gets a random session path and a single-use
  publish password valid for 60 seconds. The account token stays in the HTTP client.
  The optional in-memory password renews login when starting a later session.
- FFmpeg joins the files in playlist order into one real-time RTSP publication. It
  fits them to the first video's canvas at 25 fps, encoding H.264 with a keyframe
  every two seconds. If any file has audio, FFmpeg produces AAC and fills silence
  for silent inputs. Re-encoding must keep up with playback. The desktop creates
  no two-minute scratch files and sends no footage to the HTTP upload endpoint.
- MediaMTX records fragmented MP4s in the private `camera_spool` volume. It targets
  120 seconds per segment, cutting on a keyframe. This is configurable with
  `RTSP_SEGMENT_SECONDS`. The completed-segment hook marks each closed file
  `.ready`. **Stop** disconnects the publisher, which also closes a short tail.
  **Resume stream** requests a new path, seeks to the last reported playlist
  position and starts a new clock. Downtime remains a gap. **End session** resets
  the playlist position. Closing the application loses this in-memory position.
- The recorder remuxes each closed segment to a seekable MP4 without re-encoding.
  It registers the camera's recording and uses the normal probe, thumbnail,
  audit, private storage and playback services. Capture time comes from MediaMTX's
  first sample, using the camera timezone saved at connection. Adjacent boundaries
  in one session within 250 ms of one another use the preceding clip's end to
  absorb reception jitter. Original file dates are ignored.
- Only administrators may publish. The private recorder validates the action,
  protocol, grant, account version and active camera. Redis holds temporary
  metadata only. The RTSP TCP listener binds to loopback. Keep this local demo
  on a trusted machine. Readers and anonymous publishers are denied.
- An interrupted stream closes the current segment when MediaMTX detects the
  disconnect. Check **Camera archive** for storage confirmation. FFmpeg progress
  measures the stream sent from the desktop. After an error, reconnect and
  resume manually. The recorder retries pending closed segments with stable
  recording IDs. Inspect `docker compose logs recorder mediamtx` and free spool
  space if clips stop appearing. A crash before the close hook can leave an
  incomplete MP4 outside the archive. MediaMTX expires unmarked MP4s after 24
  hours. Pending marked files occupy disk until stored or resolved by the operator.

## Verification and scope

The automated checks in `tests/test_camera_simulator.py` use FFmpeg with synthetic
inputs and a mocked control API. `tests/test_camera_recorder.py` covers publish
authorization, time alignment, idempotent storage recovery and absence of automatic
indexing in an isolated PostgreSQL database. Run `python scripts/check.py` for
the full local validation suite.

The isolated validation gate passed with 1,791 Python tests, three skips and 13
frontend tests, including schema checks, production build and clean-up. A separate
headless run exercised the real desktop publishing code, MediaMTX, PostgreSQL,
Redis and private object storage with two synthetic files of different resolutions
and mixed audio. The default 120-second target produced 120.000 and 3.627 second
recordings with a common boundary. Each seekable H.264 file was retrieved via the
private playback API and decoded at an offset. Both were ready and unindexed.
A shorter test verified Stop and Resume with a real gap and a final short tail.
A local anonymous RTSP publish attempt and anonymous API request both returned 401.

The recording pipeline never requests AI processing. P16 remains partial until
automatic worker scheduling, recovery and bounded indexing delay are validated
against the [Stage 2 requirements](RecallCam_Cahier_des_Charges.md#32-stage-2--weeks-8-to-10-advanced).
Desktop interaction and long-running multi-camera acceptance are pending.
