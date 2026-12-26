#!/usr/bin/env python3
"""Download the selected MEVID source clips with Python 3.9+, no extra packages."""

from __future__ import annotations

import argparse
import concurrent.futures
import re
import shutil
import sys
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 5_000_000_000  # Strict decimal 5 GB cap for the selected source videos.
HOST = "mevadata-public-01.s3.amazonaws.com"
BLOCK = 1024 * 1024


@dataclass(frozen=True)
class Video:
    url: str
    camera: str
    name: str
    size: int
    etag: str | None


def read_urls(path):
    urls = list(
        dict.fromkeys(
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    )
    if not urls or len(urls) > 50:
        raise ValueError("Supply between 1 and 50 video URLs.")
    counts, targets = {}, set()
    for url in urls:
        parsed = urllib.parse.urlsplit(url)
        name = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
        match = re.search(r"\.(G\d+)\.r13\.avi$", name)
        if (
            parsed.scheme != "https"
            or parsed.netloc != HOST
            or parsed.query
            or parsed.fragment
            or not match
            or "/" in name
            or "\\" in name
        ):
            raise ValueError("Use the original official MEVID .r13.avi URLs.")
        camera = match[1]
        if (camera, name) in targets:
            raise ValueError("Two URLs point to the same camera/filename.")
        targets.add((camera, name))
        counts[camera] = counts.get(camera, 0) + 1
    if len(counts) > 5 or max(counts.values()) > 10:
        raise ValueError("The sample limit is 5 cameras and 10 videos per camera.")
    return urls


def inspect(url, stopped):
    if stopped.is_set():
        raise InterruptedError("Stopped.")
    request = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(request, timeout=30) as response:
        size = int(response.headers["Content-Length"])
        if response.status != 200 or size <= 0 or size > MAX_BYTES:
            raise ValueError("Video size is unavailable or exceeds the budget.")
        etag = response.headers.get("ETag")
    name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    camera = re.search(r"\.(G\d+)\.r13\.avi$", name)[1]
    return Video(url, camera, name, size, etag)


def destination(video, output):
    return output / video.camera / video.name


def already_downloaded(video, output):
    target = destination(video, output)
    if target.is_symlink():
        raise ValueError(f"Refusing a symlink at {target}.")
    if not target.exists():
        return False
    if not target.is_file() or target.stat().st_size != video.size:
        raise ValueError(f"Existing file has the wrong size; move/remove it first: {target}")
    return True


def discard_partial(video, output):
    partial = destination(video, output).with_name(video.name + ".part")
    if partial.is_symlink() or (partial.exists() and not partial.is_file()):
        raise ValueError(f"Refusing a non-file partial download at {partial}.")
    if partial.exists():
        # Restart incomplete files, without temporarily storing a second full copy.
        with partial.open("wb"):
            pass


def download(video, output, stopped):
    if stopped.is_set():
        return False
    target = destination(video, output)
    if already_downloaded(video, output):
        print(f"SKIP {video.camera}/{video.name} (size matches)", flush=True)
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    if partial.is_symlink():
        raise ValueError(f"Refusing a symlink at {partial}.")
    headers = {"If-Match": video.etag} if video.etag else {}
    for attempt in range(3):
        if stopped.is_set():
            return False
        try:
            request = urllib.request.Request(video.url, headers=headers)
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status != 200 or int(response.headers["Content-Length"]) != video.size:
                    raise ValueError("Remote file changed; run the script again to recheck sizes.")
                written = 0
                with partial.open("wb") as stream:
                    while written < video.size:
                        if stopped.is_set():
                            return False
                        block = response.read(min(BLOCK, video.size - written))
                        if not block:
                            raise OSError("Download ended before the expected file size.")
                        stream.write(block)
                        written += len(block)
                    if response.read(1):
                        raise OSError("Response exceeded the expected file size.")
            partial.replace(target)
            print(f"OK   {video.camera}/{video.name}", flush=True)
            return True
        except Exception as error:
            print(f"RETRY {attempt + 1}/3 {video.name}: {error}", flush=True)
            if attempt < 2:
                stopped.wait(2**attempt)
    print(f"FAIL {video.name}; rerun to retry.", flush=True)
    return False


def parallel(function, values, workers, stopped):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    try:
        return list(pool.map(function, values))
    except BaseException:
        stopped.set()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    beside_script = Path(__file__).with_name("urls.txt")
    default_urls = (
        beside_script
        if beside_script.exists()
        else Path(__file__).resolve().parents[1] / "configs/footage/mevid-sample/urls.txt"
    )
    parser.add_argument("--urls", type=Path, default=default_urls)
    parser.add_argument("--output", type=Path, default=Path.cwd() / "data/footage/mevid-sample")
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 9),
        default=1,
        help="Simultaneous requests/downloads, 1-8 (default: 1).",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Check URLs/sizes; download nothing."
    )
    args = parser.parse_args(argv)
    stopped = threading.Event()
    try:
        urls = read_urls(args.urls)
        print(f"Checking sizes for {len(urls)} videos before downloading...", flush=True)
        videos = parallel(lambda url: inspect(url, stopped), urls, args.workers, stopped)
        total = sum(video.size for video in videos)
        if total > MAX_BYTES:
            raise ValueError(f"Selection is {total / 1e9:.3f} GB, above the 5 GB limit.")
        print(
            f"{len(videos)} videos, {total / 1e9:.3f} GB total. Output: {args.output}",
            flush=True,
        )
        if args.dry_run:
            return 0
        missing = [video for video in videos if not already_downloaded(video, args.output)]
        args.output.mkdir(parents=True, exist_ok=True)
        for video in missing:
            discard_partial(video, args.output)
        required = sum(video.size for video in missing)
        if shutil.disk_usage(args.output).free < required:
            raise OSError("Not enough free disk space for the remaining videos.")
        results = parallel(
            lambda video: download(video, args.output, stopped),
            videos,
            args.workers,
            stopped,
        )
        print(f"Finished: {sum(results)}/{len(results)} available (including skipped files).")
        return 0 if all(results) else 1
    except KeyboardInterrupt:
        stopped.set()
        print(
            "\nStopped. Rerun to skip finished files and restart partial downloads.",
            file=sys.stderr,
        )
        return 130
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
