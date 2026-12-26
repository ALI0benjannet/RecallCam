"""R06 baseline grounding: curve, thresholds, R01 moments, frame sampling and the evaluation."""

import json
import math
import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from recallcam_backend.query.grounding import (
    BaselineGrounder,
    BaselineParams,
    FrameSample,
    GroundingInputError,
    GroundingRequest,
)
from recallcam_backend.query.grounding.baseline import calibrate, cosine, segments, smooth
from recallcam_backend.query.grounding.baseline_eval import (
    LocalVideoSamples,
    Query,
    load_uca,
    run,
    sample_frames,
    survqa_queries,
)
from recallcam_backend.query.ranking import grounding_window
from recallcam_shared.contracts.query import GroundedMoment, GroundingMethod, RankedResults

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
SPACE = "fake-space"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")


def candidate():
    data = json.loads((FIXTURES / "ranked_results.json").read_text(encoding="utf-8"))
    return RankedResults.model_validate(data).candidates[0]  # recording 0-10 s


class TextEncoder:
    """Maps a query to a colour direction: 'red' → (1, 0, 0), 'blue' → (0, 0, 1)."""

    model, model_version, embedding_space = "fake-siglip", "rev1", SPACE

    def __init__(self, scale=None, bias=None):
        self.logit_scale, self.logit_bias = scale, bias

    def encode(self, texts):
        return [[1.0, 0.0, 0.0] if "red" in t else [0.0, 0.0, 1.0] for t in texts]


class Frames:
    """Frames at `fps`: red inside `red`, blue elsewhere, with a small green tilt."""

    embedding_space = SPACE

    def __init__(self, red=(4.0, 9.0), end=40.0):
        self.red, self.end, self.requests = red, end, []

    def samples(self, request, fps):
        self.requests.append((request, fps))
        out, t = [], 0.0
        while t <= self.end:
            inside = self.red[0] <= t <= self.red[1]
            out.append(FrameSample(t, [1.0, 0.1, 0.0] if inside else [0.0, 0.1, 1.0]))
            t = round(t + 1 / fps, 6)
        return out


def window_for(item, end=40):
    return grounding_window(item, padding_seconds=30, recording_end=end)  # 0-40 s


# --- curve and thresholds -----------------------------------------------------


def test_cosine_and_calibration():
    assert cosine([1, 0], [2, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 3]) == pytest.approx(0.0)
    with pytest.raises(GroundingInputError):
        cosine([0, 0], [1, 0])
    assert calibrate([-1, 0, 1], None, None) == [0.0, 0.5, 1.0]
    sig = calibrate([0.1], 10.0, -2.0)[0]
    assert sig == pytest.approx(1 / (1 + math.exp(1.0)))


def test_smooth_is_centred_and_shrinks_at_edges():
    assert smooth([0, 0, 3, 0, 0], 3) == [0, 1, 1, 1, 0]
    assert smooth([1, 2], 1) == [1, 2]


def test_segments_threshold_merge_and_order():
    params = BaselineParams(relative_threshold=0.5, merge_gap_seconds=1, min_duration=1)
    times = list(range(12))
    values = [0, 0, 1, 1, 0, 1, 0, 0, 0, 0.8, 0.8, 0]
    # 2-3 and 5 merge across a 1 s gap; 9-10 is a second, weaker run.
    assert segments(times, values, (0, 11), params) == [(1.5, 5.5, 1), (8.5, 10.5, 0.8)]


def test_segments_abstain_on_flat_or_weak_curves_and_drop_short_runs():
    params = BaselineParams(min_peak=0.5)
    assert segments([0, 1, 2], [0.3, 0.3, 0.3], (0, 2), BaselineParams()) == []
    assert segments([0, 1, 2], [0.1, 0.4, 0.1], (0, 2), params) == []
    short = BaselineParams(min_duration=2)
    assert segments([0, 1, 2], [0, 1, 0], (0, 2), short) == []  # one sample spans 1 s


def test_params_are_validated_and_fingerprinted():
    with pytest.raises(GroundingInputError):
        BaselineParams(relative_threshold=1.0)
    with pytest.raises(GroundingInputError):
        BaselineParams(fps=0)
    assert BaselineParams().tag == BaselineParams().tag != BaselineParams(fps=2).tag


# --- grounder -----------------------------------------------------------------


def test_moments_follow_r01_contract():
    item, frames = candidate(), Frames()
    window = window_for(item)
    grounder = BaselineGrounder(TextEncoder(), frames)
    moments = grounder.ground("a red jacket", item, window)
    assert len(moments) == 1
    moment = moments[0]
    GroundedMoment.model_validate(moment.model_dump())
    assert moment.method == GroundingMethod.BASELINE_SIMILARITY
    assert 3 <= moment.t_start <= 4.5 and 8.5 <= moment.t_end <= 10
    assert moment.offset_start == moment.t_start - window.t_start
    assert moment.t_start_abs == window.t_start_abs + timedelta(seconds=moment.offset_start)
    assert moment.clip.t_end_abs == moment.t_end_abs
    assert moment.clip.chunk_ids == item.clip.chunk_ids
    assert moment.model_version.startswith("fake-siglip@rev1+r06/")
    assert len(moment.saliency) == 41 and max(moment.saliency) == 1.0
    request, fps = frames.requests[0]
    assert request.window == window and fps == 1.0


def test_sigmoid_calibration_keeps_the_same_moment():
    item = candidate()
    plain = BaselineGrounder(TextEncoder(), Frames()).ground("red", item, window_for(item))
    tuned = BaselineGrounder(TextEncoder(10.0, -5.0), Frames()).ground(
        "red", item, window_for(item)
    )
    assert [(m.t_start, m.t_end) for m in plain] == [(m.t_start, m.t_end) for m in tuned]
    assert tuned[0].score < plain[0].score  # calibrated probability, not cosine


def test_no_match_or_uncitable_moment_returns_nothing():
    item = candidate()
    window = window_for(item)
    # Red never appears: the curve is flat, the baseline abstains.
    assert BaselineGrounder(TextEncoder(), Frames(red=(-5, -1))).ground("red", item, window) == []
    # Moment found, but no chunk covers it: never emitted without evidence.
    grounder = BaselineGrounder(TextEncoder(), Frames(red=(25, 30)))
    assert grounder.ground("red", item, window) == []
    cited = grounder.ground("red", item, window, chunks=lambda *args: [f"{item.video_id}-000002"])
    assert cited and cited[0].clip.chunk_ids == [f"{item.video_id}-000002"]


def test_window_limits_and_spaces_are_checked():
    item = candidate()
    grounder = BaselineGrounder(TextEncoder(), Frames(), BaselineParams(max_window_seconds=20))
    with pytest.raises(GroundingInputError):
        grounder.ground("red", item, window_for(item))  # 40 s window
    with pytest.raises(GroundingInputError):
        BaselineGrounder(TextEncoder(), Frames()).ground(
            "red", item, grounding_window(item, padding_seconds=0).model_copy(update={"t_end": 5})
        )
    other = Frames()
    other.embedding_space = "other"
    with pytest.raises(GroundingInputError):
        BaselineGrounder(TextEncoder(), other).ground("red", item, window_for(item))


def test_samples_outside_the_window_are_ignored():
    item = candidate()
    window = grounding_window(item, padding_seconds=0)  # 0-10 s
    grounder = BaselineGrounder(TextEncoder(), Frames(red=(30, 35)))
    times, _ = grounder.curve("red", GroundingRequest("red", item.video_id, item.index_revision_id,
                                                      item.clip.camera_id, window))  # fmt: skip
    assert times[0] == 0 and times[-1] == 10


# --- evaluation ---------------------------------------------------------------


def coloured_video(path: Path) -> Path:
    """4 s red, then 4 s blue, 10 fps."""
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=64x48:r=10:d=4",
            "-f", "lavfi", "-i", "color=c=blue:s=64x48:r=10:d=4",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


class ColourEncoder:
    """Image side of the fake: unit mean RGB of each JPEG, read through FFmpeg."""

    embedding_space = SPACE

    def __init__(self):
        self.calls = 0

    def encode_images(self, images):
        self.calls += 1
        vectors = []
        for image in images:
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(image), "-vf", "scale=1:1",
                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                capture_output=True, check=True,
            ).stdout  # fmt: skip
            r, g, b = (value / 255 for value in raw[:3])
            norm = math.sqrt(r * r + g * g + b * b) or 1.0
            vectors.append([r / norm, g / norm, b / norm])
        return vectors


@needs_ffmpeg
def test_sample_frames_times_frames_on_the_recording_timeline(tmp_path):
    video = coloured_video(tmp_path / "clip.mp4")
    frames = sample_frames(video, 2.0, 7.0, 1.0, tmp_path)
    times = [t for t, _ in frames]
    assert len(times) == 5
    assert all(abs(t - expected) < 0.11 for t, expected in zip(times, [2, 3, 4, 5, 6], strict=True))
    with pytest.raises(GroundingInputError):
        sample_frames(video, 3.0, 3.0, 1.0, tmp_path)


@needs_ffmpeg
def test_evaluation_report_on_a_synthetic_video(tmp_path):
    video = coloured_video(tmp_path / "clip.mp4")
    queries = [
        Query("clip#0", "clip", "a red screen", 8.0, ((0.0, 4.0),)),
        Query("clip#1", "clip", "a blue screen", 8.0, ((4.0, 8.0),)),
        Query("gone#0", "gone", "anything", 8.0, ((0.0, 1.0),)),
        Query("long#0", "long", "anything", 900.0, ((0.0, 1.0),)),
    ]
    encoder = ColourEncoder()
    params = BaselineParams(smoothing_seconds=1, relative_threshold=0.5)
    report = run(
        queries,
        lambda name: video if name in ("clip", "long") else None,
        lambda path: BaselineGrounder(TextEncoder(), LocalVideoSamples(path, encoder), params),
        max_window=300,
    )
    assert report["skipped"] == {"missing_video": 1, "window_too_long": 1}
    assert report["metrics"]["n"] == 2 and report["metrics"]["R1@0.7"] == 100.0
    assert report["outcomes"] == {"hit": 2}
    assert report["by_length"]["<5s"]["n"] == 2
    assert encoder.calls == 1  # frames decoded and encoded once per video


@needs_ffmpeg
def test_evaluation_with_padded_windows_around_each_span(tmp_path):
    video = coloured_video(tmp_path / "clip.mp4")
    queries = [Query("clip#0", "clip", "a blue screen", 8.0, ((5.0, 6.0),))]
    report = run(
        queries,
        lambda name: video,
        lambda path: BaselineGrounder(
            TextEncoder(),
            LocalVideoSamples(path, ColourEncoder()),
            BaselineParams(smoothing_seconds=1),
        ),
        max_window=3,
        padding=1.0,  # window 4-7 s, all blue: flat curve, the baseline abstains
    )
    assert report["outcomes"] == {"abstained": 1}
    too_long = run(queries, lambda name: video, lambda path: None, max_window=2, padding=1.0)
    assert too_long["skipped"]["window_too_long"] == 1


def test_load_uca_flattens_sentences(tmp_path):
    path = tmp_path / "uca.json"
    path.write_text(
        json.dumps(
            {
                "Abuse001_x264": {
                    "duration": 30.0,
                    "timestamps": [[1.0, 4.5], [6.0, 6.0]],
                    "sentences": ["A man hits a woman.", "Empty span."],
                }
            }
        ),
        encoding="utf-8",
    )
    queries = load_uca(path)
    assert queries == [
        Query("Abuse001_x264#0", "Abuse001_x264", "A man hits a woman.", 30.0, ((1.0, 4.5),))
    ]


@needs_ffmpeg
@pytest.mark.skipif(
    os.environ.get("RECALLCAM_SIGLIP_TEST") != "1", reason="set RECALLCAM_SIGLIP_TEST=1"
)
def test_real_siglip_grounds_colours_in_english_and_french(tmp_path):
    from recallcam_shared.contracts.processing_config import ModelSettings
    from recallcam_shared.embeddings.siglip import SigLIPEncoder

    encoder = SigLIPEncoder(
        ModelSettings(
            model_id="google/siglip-base-patch16-256-multilingual",
            model_version="8952a4eafcde3cb7ab46b1dd629b33f8784ca9c6",
            embedding_space="siglip-base-256-multilingual",
            dimensions=768,
        ),
        device="cpu",
    )
    assert encoder.logit_scale and encoder.logit_bias is not None
    video = coloured_video(tmp_path / "clip.mp4")
    grounder = BaselineGrounder(
        encoder, LocalVideoSamples(video, encoder), BaselineParams(smoothing_seconds=1)
    )
    window = grounding_window(candidate(), padding_seconds=0).model_copy(update={"t_end": 8.0})
    request = GroundingRequest("q", candidate().video_id, candidate().index_revision_id,
                               candidate().clip.camera_id, window)  # fmt: skip
    for red, blue in (("a red screen", "a blue screen"), ("un écran rouge", "un écran bleu")):
        assert grounder.predict(red, request)[0][1] <= 4.5
        assert grounder.predict(blue, request)[0][0] >= 3.5


def survqa_item(item_id, kind="Q4", answerable=True, days=("citic-dev-pc",), evidence=None):
    return {
        "id": item_id,
        "camera_days": list(days),
        "question": f" {item_id}? ",
        "type": kind,
        "answerable": answerable,
        "period": {"start": "2021-10-06T22:00:00+02:00", "end": "2021-10-06T22:08:54+02:00"},
        "evidence": (
            evidence
            if evidence is not None
            else [
                {"start": "2021-10-06T22:05:42+02:00", "end": "2021-10-06T22:05:59+02:00"},
                {"start": "2021-10-06T22:02:25+02:00", "end": "2021-10-06T22:02:41+02:00"},
            ]
        ),
    }


def test_survqa_queries_keep_moment_questions_on_one_camera_day():
    items = [
        survqa_item("q4"),
        survqa_item("q1", kind="Q1"),
        survqa_item("count", kind="Q2"),
        survqa_item("summary", kind="Q3"),
        survqa_item("none", answerable=False, evidence=[]),
        survqa_item("two-days", days=("citic-dev-pc", "citic-dev-pf")),
    ]
    queries = survqa_queries(items)
    assert [q.query_id for q in queries] == ["q4", "q1"]
    assert queries[0] == Query("q4", "citic-dev-pc", "q4?", 534.0, ((145.0, 161.0), (342.0, 359.0)))


@needs_ffmpeg
def test_evaluation_reads_the_top_moment_against_its_best_span(tmp_path):
    video = coloured_video(tmp_path / "clip.mp4")
    queries = [Query("clip#0", "clip", "a blue screen", 8.0, ((0.0, 1.0), (4.0, 8.0)))]

    def grounder(path):
        return BaselineGrounder(
            TextEncoder(),
            LocalVideoSamples(path, ColourEncoder()),
            BaselineParams(smoothing_seconds=1, relative_threshold=0.5),
        )

    report = run(queries, lambda name: video, grounder, max_window=300)
    assert report["outcomes"] == {"hit": 1}
    assert report["queries"][0]["truth"] == (4.0, 8.0)
    assert report["queries"][0]["spans"] == 2
    padded = run(queries, lambda name: video, grounder, max_window=8, padding=0.0)
    assert padded["skipped"]["window_too_long"] == 0  # window 0-8 s covers both spans
