"""Moment-retrieval metrics shared by R06 (baseline), R07 (trained) and R16 (evaluation).

Spans are (start, end) seconds within one video or window. A query may have
several ground-truth spans (QVHighlights): a prediction matches the best one.

- R1@IoU: the top-1 prediction overlaps a ground truth with IoU >= threshold.
- mIoU: mean best IoU of the top-1 prediction.
- mAP@IoU: per-query average precision of the ranked predictions (each ground
  truth matched once, all-point interpolation), averaged over queries.
  mAP_avg averages thresholds 0.50, 0.55, ..., 0.95.

Report public-benchmark numbers from the training library's official evaluator;
use these functions for RecallCam windows (UCA) and baseline/trained comparisons.
"""

from collections.abc import Sequence
from dataclasses import dataclass

Span = tuple[float, float]
R1_THRESHOLDS = (0.3, 0.5, 0.7)
MAP_THRESHOLDS = tuple(round(0.5 + 0.05 * i, 2) for i in range(10))


@dataclass(frozen=True)
class Prediction:
    start: float
    end: float
    score: float


@dataclass(frozen=True)
class GroundingExample:
    query_id: str
    predictions: Sequence[Prediction]  # any order; ranked by score here
    ground_truth: Sequence[Span]


def iou(a: Span, b: Span) -> float:
    intersection = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    union = max(a[1], b[1]) - min(a[0], b[0])
    return intersection / union if union > 0 else 0.0


def _ranked(example: GroundingExample) -> list[Prediction]:
    return sorted(example.predictions, key=lambda p: p.score, reverse=True)


def _best_iou(prediction: Prediction, truths: Sequence[Span]) -> float:
    return max((iou((prediction.start, prediction.end), t) for t in truths), default=0.0)


def average_precision(example: GroundingExample, threshold: float) -> float:
    truths = list(example.ground_truth)
    if not truths:
        raise ValueError(f"{example.query_id}: grounding examples need a ground-truth span")
    matched = [False] * len(truths)
    precisions, hits = [], 0
    for rank, prediction in enumerate(_ranked(example), start=1):
        scores = [iou((prediction.start, prediction.end), t) for t in truths]
        best = max(
            (i for i in range(len(truths)) if not matched[i] and scores[i] >= threshold),
            key=lambda i: scores[i],
            default=None,
        )
        if best is not None:
            matched[best] = True
            hits += 1
            precisions.append(hits / rank)
    if not precisions:
        return 0.0
    # All-point interpolation: precision at each recall level is the max to its right.
    for i in range(len(precisions) - 2, -1, -1):
        precisions[i] = max(precisions[i], precisions[i + 1])
    return sum(precisions) / len(truths)


def evaluate(examples: Sequence[GroundingExample]) -> dict[str, float]:
    if not examples:
        raise ValueError("No grounding examples to evaluate.")
    report: dict[str, float] = {"n": float(len(examples))}
    top_ious = []
    for example in examples:
        ranked = _ranked(example)
        if not example.ground_truth:
            raise ValueError(f"{example.query_id}: grounding examples need a ground-truth span")
        top_ious.append(_best_iou(ranked[0], example.ground_truth) if ranked else 0.0)
    for threshold in R1_THRESHOLDS:
        hits = sum(value >= threshold for value in top_ious)
        report[f"R1@{threshold}"] = 100.0 * hits / len(examples)
    report["mIoU"] = 100.0 * sum(top_ious) / len(examples)
    per_threshold = {
        t: 100.0 * sum(average_precision(e, t) for e in examples) / len(examples)
        for t in MAP_THRESHOLDS
    }
    report["mAP@0.5"] = per_threshold[0.5]
    report["mAP@0.75"] = per_threshold[0.75]
    report["mAP_avg"] = sum(per_threshold.values()) / len(per_threshold)
    return report
