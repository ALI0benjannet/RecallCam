"""R07 grounding checks: metrics on hand-computed cases and the adapter with a fake model."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from recallcam_backend.query.grounding import (
    GroundingExample,
    MomentPrediction,
    Prediction,
    TrainedGrounder,
    average_precision,
    evaluate,
    iou,
)
from recallcam_backend.query.ranking import grounding_window
from recallcam_shared.contracts.query import GroundedMoment, GroundingMethod, RankedResults

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"


def example(predictions, truths, qid="q"):
    return GroundingExample(qid, [Prediction(*p) for p in predictions], truths)


# --- metrics --------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [((0, 10), (0, 10), 1.0), ((0, 10), (5, 15), 5 / 15), ((0, 5), (5, 10), 0.0)],
)
def test_iou(a, b, expected):
    assert iou(a, b) == pytest.approx(expected)


def test_recall_at_one_uses_top_score_and_best_truth():
    examples = [
        example([(0, 10, 0.9), (20, 30, 0.1)], [(40, 50), (0, 8)]),  # top IoU 0.8
        example([(0, 10, 0.2), (20, 30, 0.8)], [(0, 10)]),  # top-1 misses
    ]
    report = evaluate(examples)
    assert report["R1@0.5"] == 50.0 and report["R1@0.7"] == 50.0
    assert report["mIoU"] == pytest.approx(40.0)
    assert report["n"] == 2


def test_average_precision_matches_each_truth_once():
    # Ranked: hit (P=1/1), duplicate of the same truth (FP), hit (P=2/3).
    ex = example([(0, 10, 0.9), (0, 10, 0.8), (20, 30, 0.7)], [(0, 10), (20, 30)])
    assert average_precision(ex, 0.5) == pytest.approx((1 + 2 / 3) / 2)


def test_average_precision_interpolates():
    # FP first, then hit: precision 1/2 at full recall.
    ex = example([(50, 60, 0.9), (0, 10, 0.5)], [(0, 10)])
    assert average_precision(ex, 0.5) == pytest.approx(0.5)


def test_perfect_predictions_score_100():
    report = evaluate([example([(0, 10, 1.0)], [(0, 10)])])
    assert report["R1@0.7"] == report["mAP@0.75"] == report["mAP_avg"] == 100.0


def test_missing_ground_truth_rejected():
    with pytest.raises(ValueError):
        evaluate([example([(0, 10, 1.0)], [])])


def test_empty_predictions_score_zero():
    report = evaluate([example([], [(0, 10)])])
    assert report["R1@0.3"] == 0.0 and report["mAP_avg"] == 0.0


# --- adapter ----------------------------------------------------------------


def candidate():
    data = json.loads((FIXTURES / "ranked_results.json").read_text(encoding="utf-8"))
    return RankedResults.model_validate(data).candidates[0]  # recording 0-10 s


class FakePredictor:
    model_version = "fake-qd-detr/0.1"
    max_window_seconds = 150.0

    def __init__(self, windows, saliency=None):
        self.windows, self.saliency, self.requests = windows, saliency, []

    def predict(self, request):
        self.requests.append(request)
        return MomentPrediction(self.windows, self.saliency)


def test_grounded_moments_follow_r01_contract():
    item = candidate()
    window = grounding_window(item, padding_seconds=30, recording_end=40)  # 0-40 s
    predictor = FakePredictor([(2, 5, 0.9), (2.2, 5.1, 0.8), (6, 9, 1.4)], saliency=[1, 3, 5])
    moments = TrainedGrounder(predictor).ground("red backpack entering", item, window)
    assert [(m.t_start, m.t_end) for m in moments] == [(6, 9), (2, 5)]  # sorted, NMS removed one
    first = moments[0]
    GroundedMoment.model_validate(first.model_dump())
    assert first.score == 1.0 and first.method == GroundingMethod.TRAINED
    assert first.clip.t_start_abs == window.t_start_abs + timedelta(seconds=6)
    assert first.saliency == [0.0, 0.5, 1.0]
    assert predictor.requests[0].window == window


def test_clamps_and_drops_tiny_or_uncitable_windows():
    item = candidate()
    window = grounding_window(item, padding_seconds=30, recording_end=40)
    predictor = FakePredictor([(-3, 4, 0.9), (8, 8.2, 0.8), (25, 35, 0.7)])
    moments = TrainedGrounder(predictor).ground("q", item, window)
    # (-3, 4) clamped to (0, 4); 0.2 s too short; (25, 35) lies outside the cited chunks.
    assert [(m.t_start, m.t_end) for m in moments] == [(0, 4)]


def test_window_longer_than_model_limit_rejected():
    item = candidate()
    window = grounding_window(item, padding_seconds=200)  # 0-210 s
    with pytest.raises(ValueError):
        TrainedGrounder(FakePredictor([])).ground("q", item, window)


def test_custom_chunk_lookup_cites_padded_region():
    item = candidate()
    window = grounding_window(item, padding_seconds=30, recording_end=40)
    padded = f"{item.video_id}-000002"
    moments = TrainedGrounder(FakePredictor([(25, 28, 0.7)])).ground(
        "q", item, window, chunks=lambda video, revision, start, end: [padded]
    )
    assert moments[0].clip.chunk_ids == [padded]
