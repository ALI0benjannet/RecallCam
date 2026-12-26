"""Download control flow with mocked HTTP; no MEVID footage is fetched."""

import csv
import importlib.util
import io
import sys
import threading
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mevid_download", ROOT / "scripts/download_mevid.py")
downloader = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = downloader
SPEC.loader.exec_module(downloader)
SAMPLE = ROOT / "configs/footage/mevid-sample"


def urls():
    return downloader.read_urls(SAMPLE / "urls.txt")[:2]


class Response(io.BytesIO):
    status = 200

    def __init__(self, body=b"abc", size=3):
        super().__init__(body)
        self.headers = {"Content-Length": str(size), "ETag": '"stable"'}


def test_committed_sample_has_exact_camera_counts_sizes_and_original_urls():
    with (SAMPLE / "videos.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == 50
    assert Counter(row["camera"] for row in rows) == {
        "G419": 10,
        "G420": 10,
        "G421": 10,
        "G423": 10,
        "G424": 10,
    }
    assert {row["url"] for row in rows} == set(downloader.read_urls(SAMPLE / "urls.txt"))
    assert sum(int(row["size"]) for row in rows) == 4_284_089_538 < downloader.MAX_BYTES
    for row in rows:
        assert f'.{row["camera"]}.r13.avi' in row["url"]


@pytest.mark.parametrize("workers", [1, 3])
def test_download_groups_by_camera_then_skips_complete_files(tmp_path, monkeypatch, workers):
    source = tmp_path / "urls.txt"
    selected = [urls()[0], downloader.read_urls(SAMPLE / "urls.txt")[10]]
    source.write_text("\n".join(selected))
    calls = []

    def open_url(request, **kwargs):
        calls.append(request)
        return Response()

    monkeypatch.setattr(downloader.urllib.request, "urlopen", open_url)
    output = tmp_path / "footage"
    args = ["--urls", str(source), "--output", str(output), "--workers", str(workers)]
    assert downloader.main(args) == 0
    for url, camera in zip(selected, ["G419", "G420"], strict=True):
        target = output / camera / url.rsplit("/", 1)[-1]
        assert target.read_bytes() == b"abc"
        assert not target.with_name(target.name + ".part").exists()
    gets = [request for request in calls if request.get_method() == "GET"]
    assert len(gets) == 2 and all(r.get_header("If-match") == '"stable"' for r in gets)
    assert downloader.main(args) == 0
    assert sum(request.get_method() == "GET" for request in calls) == 2


def test_dry_run_uses_only_head_and_creates_no_output(tmp_path, monkeypatch):
    calls = []

    def open_url(request, **kwargs):
        calls.append(request.get_method())
        return Response()

    monkeypatch.setattr(downloader.urllib.request, "urlopen", open_url)
    output = tmp_path / "no-download"
    assert downloader.main(["--dry-run", "--output", str(output)]) == 0
    assert calls == ["HEAD"] * 50
    assert not output.exists()


def test_budget_excess_refuses_gets_and_output_creation(tmp_path, monkeypatch):
    source = tmp_path / "urls.txt"
    source.write_text("\n".join(urls()))
    calls = []

    def open_url(request, **kwargs):
        calls.append(request.get_method())
        return Response(size=3_000_000_000)

    monkeypatch.setattr(downloader.urllib.request, "urlopen", open_url)
    output = tmp_path / "no-download"
    assert downloader.main(["--urls", str(source), "--output", str(output)]) == 1
    assert calls == ["HEAD", "HEAD"]
    assert not output.exists()


def test_truncated_response_retries_without_finalizing_and_restarts_partial(tmp_path, monkeypatch):
    client = Mock(return_value=Response(body=b"ab", size=3))
    # A fresh response is required for each retry.
    client.side_effect = lambda *a, **kw: Response(body=b"ab", size=3)
    monkeypatch.setattr(downloader.urllib.request, "urlopen", client)
    stopped = Mock()
    stopped.is_set.return_value = False
    video = downloader.Video(urls()[0], "G419", "test.avi", 3, '"stable"')
    assert downloader.download(video, tmp_path, stopped) is False
    target = downloader.destination(video, tmp_path)
    assert not target.exists() and target.with_name("test.avi.part").stat().st_size == 2
    assert client.call_count == 3
    downloader.discard_partial(video, tmp_path)
    assert target.with_name("test.avi.part").stat().st_size == 0
    client.side_effect = lambda *a, **kw: Response()
    assert downloader.download(video, tmp_path, stopped) is True
    assert target.read_bytes() == b"abc"


def test_existing_wrong_size_and_changed_remote_object_are_not_overwritten(tmp_path, monkeypatch):
    video = downloader.Video(urls()[0], "G419", "test.avi", 3, '"stable"')
    target = downloader.destination(video, tmp_path)
    target.parent.mkdir()
    target.write_bytes(b"existing")
    with pytest.raises(ValueError, match="wrong size"):
        downloader.already_downloaded(video, tmp_path)
    assert target.read_bytes() == b"existing"
    target.unlink()
    client = Mock(side_effect=lambda *a, **kw: Response(size=4))
    monkeypatch.setattr(downloader.urllib.request, "urlopen", client)
    stopped = Mock()
    stopped.is_set.return_value = False
    assert downloader.download(video, tmp_path, stopped) is False
    assert not target.exists()


def test_invalid_urls_refused_and_pool_failure_sets_stop(tmp_path):
    source = tmp_path / "urls.txt"
    source.write_text("https://other.invalid/video.G419.r13.avi")
    with pytest.raises(ValueError, match="official"):
        downloader.read_urls(source)
    stopped = threading.Event()
    with pytest.raises(ZeroDivisionError):
        downloader.parallel(lambda _: 1 / 0, [1], 1, stopped)
    assert stopped.is_set()
