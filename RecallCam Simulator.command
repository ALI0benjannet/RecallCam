#!/bin/bash
# Finder starts with a minimal PATH and an arbitrary working directory.
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

fail() {
    if [[ -x /usr/bin/osascript ]]; then
        /usr/bin/osascript -e 'on run argv' -e 'display alert "RecallCam Simulator" message (item 1 of argv) as critical' -e 'end run' "$1"
    else
        echo "$1" >&2
    fi
    exit 1
}

for tool in ffmpeg ffprobe; do
    command -v "$tool" >/dev/null || fail "Missing $tool. Install FFmpeg and open the launcher again."
done

for interpreter in .venv/bin/python python3 python; do
    if "$interpreter" -c 'import sys, tkinter, httpx; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$interpreter" scripts/camera_simulator.py "$@"
    fi
done
fail "Install Python 3.11 or newer with Tk and HTTPX. See docs/Camera_Simulator.md for setup."
