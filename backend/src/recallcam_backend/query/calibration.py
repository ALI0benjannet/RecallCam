"""R11 answer confidence: retrieval and verification scores -> probability of a right answer.

Nothing is guessed: without a calibration fitted on labelled validation answers (SurvQA,
R15), the confidence stays empty and no threshold applies.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from recallcam_shared.contracts.answer import Citation

MIN_SAMPLES = 30
_STEPS, _RATE, _L2 = 3000, 0.5, 0.01


@dataclass(frozen=True)
class Signals:
    """Evidence strength of one answer, taken from its best cited clip."""

    score: float
    retrievers: int
    verified: bool

    @classmethod
    def of(cls, cited: Sequence[Citation]) -> Self | None:
        """None when no cited clip was ranked, as for summaries read directly."""
        ranked = [c for c in cited if c.score is not None]
        if not ranked:
            return None
        best = max(ranked, key=lambda c: c.score)
        return cls(best.score, len(best.found_by), any(c.verified is True for c in cited))

    def values(self) -> tuple[float, float, float]:
        return (self.score, float(self.retrievers), float(self.verified))


@dataclass(frozen=True)
class LabelledAnswer:
    signals: Signals
    correct: bool  # False also for any answer to an unanswerable question


class Calibration(BaseModel):
    """Versioned logistic model. Refit it whenever the ranker or reranker changes."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    version: str = Field(min_length=1)
    dataset: str = Field(min_length=1)  # validation split used, never the test split
    ranker: str = Field(min_length=1)  # score source, because scales differ
    samples: int = Field(ge=MIN_SAMPLES)
    means: tuple[float, float, float]
    scales: tuple[float, float, float]
    weights: tuple[float, float, float]
    bias: float
    abstain_below: float = Field(ge=0, le=1)

    @classmethod
    def load(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def confidence(self, signals: Signals) -> float:
        scaled = _scale(signals.values(), self.means, self.scales)
        return _sigmoid(self.bias + sum(w * x for w, x in zip(self.weights, scaled, strict=True)))


def fit(
    answers: Sequence[LabelledAnswer], *, version: str, dataset: str, ranker: str
) -> Calibration:
    """Fit on validation answers and choose the abstention threshold on the same split."""
    labels = [float(a.correct) for a in answers]
    if len(answers) < MIN_SAMPLES or len(set(labels)) < 2:
        raise ValueError(f"Calibration needs {MIN_SAMPLES} answers, some right and some wrong.")
    rows = [a.signals.values() for a in answers]
    columns = list(zip(*rows, strict=True))
    means = tuple(math.fsum(c) / len(c) for c in columns)
    scales = tuple(
        math.sqrt(math.fsum((x - m) ** 2 for x in c) / len(c)) or 1.0
        for c, m in zip(columns, means, strict=True)
    )
    scaled = [_scale(row, means, scales) for row in rows]

    weights, bias = [0.0, 0.0, 0.0], 0.0
    for _ in range(_STEPS):
        errors = [
            _sigmoid(bias + sum(w * x for w, x in zip(weights, row, strict=True))) - label
            for row, label in zip(scaled, labels, strict=True)
        ]
        bias -= _RATE * math.fsum(errors) / len(rows)
        for i in range(3):
            slope = math.fsum(e * row[i] for e, row in zip(errors, scaled, strict=True))
            weights[i] -= _RATE * (slope / len(rows) + _L2 * weights[i])

    draft = Calibration(
        version=version,
        dataset=dataset,
        ranker=ranker,
        samples=len(rows),
        means=means,
        scales=scales,
        weights=tuple(weights),
        bias=bias,
        abstain_below=0,
    )
    scores = [draft.confidence(a.signals) for a in answers]
    return draft.model_copy(update={"abstain_below": _threshold(scores, labels)})


def calibration_error(scores: Sequence[float], labels: Sequence[bool], bins: int = 10) -> float:
    """Expected calibration error: mean gap between confidence and observed accuracy."""
    if not scores or len(scores) != len(labels):
        raise ValueError("Give one label per score.")
    groups: dict[int, list[tuple[float, bool]]] = {}
    for score, label in zip(scores, labels, strict=True):
        groups.setdefault(min(int(score * bins), bins - 1), []).append((score, label))
    gaps = (
        abs(math.fsum(s for s, _ in group) - sum(label for _, label in group))
        for group in groups.values()
    )
    return math.fsum(gaps) / len(scores)


def _threshold(scores: Sequence[float], labels: Sequence[float]) -> float:
    """Best balance between keeping right answers and refusing wrong ones.

    On a tie the lowest threshold wins, so the system abstains less.
    """
    right = [s for s, label in zip(scores, labels, strict=True) if label]
    wrong = [s for s, label in zip(scores, labels, strict=True) if not label]

    def balance(limit: float) -> float:
        kept = sum(s >= limit for s in right) / len(right)
        refused = sum(s < limit for s in wrong) / len(wrong)
        return kept + refused

    return max([0.0, *sorted(set(scores))], key=balance)


def _scale(
    values: Sequence[float], means: Sequence[float], scales: Sequence[float]
) -> tuple[float, ...]:
    return tuple((x - m) / s for x, m, s in zip(values, means, scales, strict=True))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1 / (1 + math.exp(-x))
    return math.exp(x) / (1 + math.exp(x))
