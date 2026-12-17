"""Two people label every question. Compare them, then keep one verified label.

The first labels are never edited to match: a disagreement is settled in `resolutions.csv`,
so the reported agreement stays the real one.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from recallcam_backend.query.evaluation.survqa.records import (
    Benchmark,
    Interval,
    Label,
    Question,
)

IOU_THRESHOLD = 0.5  # specification 9.1


class State(StrEnum):
    UNASSIGNED = "unassigned"
    TO_REVIEW = "to_review"
    TO_RESOLVE = "to_resolve"
    VERIFIED = "verified"
    DROPPED = "dropped"


@dataclass(frozen=True)
class VerifiedItem:
    question: Question
    label: Label


def iou(a: Interval, b: Interval) -> float:
    if a.camera_day != b.camera_day:
        return 0.0
    shared = (min(a.end, b.end) - max(a.start, b.start)).total_seconds()
    if shared <= 0:
        return 0.0
    return shared / (max(a.end, b.end) - min(a.start, b.start)).total_seconds()


def match(first: Sequence[Interval], second: Sequence[Interval]) -> list[float]:
    """IoU of the best one-to-one pairs, highest first. Each interval is used once."""
    pairs = sorted(
        ((iou(a, b), i, j) for i, a in enumerate(first) for j, b in enumerate(second)),
        reverse=True,
    )
    used_first, used_second, found = set(), set(), []
    for score, i, j in pairs:
        if score > 0 and i not in used_first and j not in used_second:
            used_first.add(i)
            used_second.add(j)
            found.append(score)
    return found


def same_answer(data: Benchmark, question: Question) -> bool | None:
    """None when free-text answers still need a human judgement."""
    first, second = question.label, data.reviews[question.id].label
    if first.answerable != second.answerable:
        return False
    if not first.answerable:
        return True
    if question.type in ("Q2", "Q6"):
        return first.value == second.value
    resolution = data.resolutions.get(question.id)
    if resolution and resolution.same_answer is not None:
        return resolution.same_answer
    # The moment is the answer of Q1, Q4 and Q5. A summary needs a person to compare it.
    return None if question.type == "Q3" else same_evidence(first, second)


def same_evidence(first: Label, second: Label) -> bool:
    good = sum(score >= IOU_THRESHOLD for score in match(first.evidence, second.evidence))
    return good == len(first.evidence) == len(second.evidence)


def state(data: Benchmark, question: Question) -> State:
    review = data.reviews.get(question.id)
    if review is None:
        return State.UNASSIGNED
    if review.label is None:
        return State.TO_REVIEW
    if resolution := data.resolutions.get(question.id):
        if resolution.decision == "drop":
            return State.DROPPED
        needs_judgement = same_answer(data, question) is None
        return State.TO_RESOLVE if needs_judgement else State.VERIFIED
    agreed = same_answer(data, question) and same_evidence(question.label, review.label)
    return State.VERIFIED if agreed else State.TO_RESOLVE


def verified(data: Benchmark) -> list[VerifiedItem]:
    items = []
    for question in data.questions.values():
        if state(data, question) != State.VERIFIED:
            continue
        label = question.label
        if resolution := data.resolutions.get(question.id):
            if resolution.decision == "reviewer":
                label = data.reviews[question.id].label
            elif resolution.decision == "new":
                label = resolution.label
        items.append(VerifiedItem(question, label))
    return items


def agreement(data: Benchmark) -> dict[str, float | int | None]:
    """Over all double-labelled questions, before any resolution, dropped ones included."""
    pairs = [
        (q, data.reviews[q.id].label)
        for q in data.questions.values()
        if q.id in data.reviews and data.reviews[q.id].label is not None
    ]
    answers = [same_answer(data, q) for q, _ in pairs]
    judged = [a for a in answers if a is not None]
    scores: list[float] = []
    for question, second in pairs:
        if question.label.answerable and second.answerable:
            found = match(question.label.evidence, second.evidence)
            # An interval marked by one person only counts as no overlap.
            most = max(len(question.label.evidence), len(second.evidence))
            scores += found + [0.0] * (most - len(found))
    return {
        "double_labelled": len(pairs),
        "answers_to_judge": len(answers) - len(judged),
        "same_answer_percent": _percent(judged),
        "answerable_kappa": _kappa([(q.label.answerable, s.answerable) for q, s in pairs]),
        "intervals": len(scores),
        "iou_at_least_0.5_percent": _percent([s >= IOU_THRESHOLD for s in scores]),
        "mean_iou": round(sum(scores) / len(scores), 3) if scores else None,
    }


def _percent(values: Sequence[bool]) -> float | None:
    return round(100 * sum(values) / len(values), 1) if values else None


def _kappa(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa. None when chance alone explains everything (one single class)."""
    if not pairs:
        return None
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    first, second = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    chance = first * second + (1 - first) * (1 - second)
    return round((observed - chance) / (1 - chance), 3) if chance < 1 else None
