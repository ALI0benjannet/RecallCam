"""SurvQA coordination: review assignment, progress, split, freeze and export."""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from itertools import product
from pathlib import Path
from typing import Literal

from recallcam_backend.query.evaluation.survqa.comparison import (
    State,
    VerifiedItem,
    agreement,
    state,
    verified,
)
from recallcam_backend.query.evaluation.survqa.records import (
    REVIEW_COLUMNS,
    Benchmark,
    CameraDay,
    Interval,
    Question,
    Split,
    read_rows,
    write_rows,
)

# Specification 9.1 and Team_Work_Split.md.
QUESTIONS = (400, 600)
UNANSWERABLE_PERCENT = 15
CAMERA_DAYS = (5, 8)
DAY_HOURS = (2, 8)
TOTAL_HOURS = 20
TEST_SHARE = 0.6  # team choice: validation must still calibrate R11
MAX_GROUPS = 16
LOCK = "test.lock.json"


class NotReady(ValueError):
    pass


# --- Reviews ----------------------------------------------------------------


def assign(data: Benchmark) -> dict[str, int]:
    """Give each new question to the colleague with the fewest reviews, without its answer."""
    if data.problems:
        raise NotReady("Fix the problems reported by `check` first.")
    load = Counter({name: 0 for name in data.manifest.annotators})
    load.update(review.reviewer for review in data.reviews.values())
    added = defaultdict(list)
    for question in sorted(data.questions.values(), key=lambda q: q.id):
        if question.id in data.reviews:
            continue
        others = (n for n in data.manifest.annotators if n != question.author)
        reviewer = min(others, key=lambda n: (load[n], n))
        load[reviewer] += 1
        row = dict.fromkeys(REVIEW_COLUMNS, "")
        row |= {
            "id": question.id,
            "camera_days": " ".join(question.camera_days),
            "language": question.language,
            "type": question.type,
            "question": question.question,
        }
        added[reviewer].append(row)
    for reviewer, rows in added.items():
        path = data.root / "reviews" / f"{reviewer}.csv"
        path.parent.mkdir(exist_ok=True)
        existing = [r for _, r in read_rows(path, REVIEW_COLUMNS)] if path.exists() else []
        write_rows(path, REVIEW_COLUMNS, existing + rows)
    return {name: len(rows) for name, rows in sorted(added.items())}


# --- Progress ---------------------------------------------------------------


def progress(data: Benchmark) -> dict:
    states = {q.id: state(data, q) for q in data.questions.values()}
    kept = [q for q in data.questions.values() if states[q.id] != State.DROPPED]
    development = [q for q in kept if data.is_development(q)]
    kept = [q for q in kept if not data.is_development(q)]
    final = [item for item in verified(data) if not data.is_development(item.question)]
    days = data.benchmark_days
    hours = sum(day.hours for day in days)
    unanswerable = sum(not item.label.answerable for item in final)
    share = round(100 * unanswerable / len(final), 1) if final else 0.0
    targets = {
        f"{QUESTIONS[0]}-{QUESTIONS[1]} verified questions": len(final),
        f"at least {UNANSWERABLE_PERCENT} % unanswerable": share,
        f"{CAMERA_DAYS[0]}-{CAMERA_DAYS[1]} camera-days": len(days),
        f"at least {TOTAL_HOURS} hours": round(hours, 1),
    }
    return {
        "targets": targets,
        "missing": _missing(data, final),
        "states": {s.value: sum(v == s for v in states.values()) for s in State},
        "by_type": _count(q.type for q in kept),
        "by_language": _count(q.language for q in kept),
        "by_difficulty": _count(q.difficulty for q in kept),
        "by_split": _count(data.split_of(q) or "none" for q in kept),
        "annotators": {
            name: {
                "written": sum(q.author == name for q in kept),
                "to_review": sum(
                    r.reviewer == name and r.label is None for r in data.reviews.values()
                ),
            }
            for name in data.manifest.annotators
        },
        "to_resolve": sorted(i for i, s in states.items() if s == State.TO_RESOLVE),
        "development": {
            "camera_days": sum(day.development for day in data.manifest.camera_days),
            "questions": len(development),
        },
    }


def _missing(data: Benchmark, final: list[VerifiedItem]) -> list[str]:
    """Specification requirements not met yet, in plain words."""
    days = data.benchmark_days
    found = []
    if len(final) < QUESTIONS[0]:
        found.append(f"{QUESTIONS[0] - len(final)} more verified questions")
    if len(final) > QUESTIONS[1]:
        found.append(f"more than {QUESTIONS[1]} questions")
    if final:
        share = 100 * sum(not item.label.answerable for item in final) / len(final)
        if share < UNANSWERABLE_PERCENT:
            found.append(f"unanswerable questions: {share:.1f} %")
    for name, wanted in (
        ("type", ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6")),
        ("language", ("en", "fr", "ar")),
        ("difficulty", ("single_hop", "multi_hop", "long_range")),
    ):
        present = {getattr(item.question, name) for item in final}
        if absent := [v for v in wanted if v not in present]:
            found.append(f"no verified question with {name} {', '.join(absent)}")
    if not CAMERA_DAYS[0] <= len(days) <= CAMERA_DAYS[1]:
        found.append(f"camera-days: {len(days)}")
    for day in days:
        if not DAY_HOURS[0] <= day.hours <= DAY_HOURS[1]:
            found.append(f"{day.id} lasts {day.hours:.1f} h, not {DAY_HOURS[0]} to {DAY_HOURS[1]}")
    if sum(day.hours for day in days) < TOTAL_HOURS:
        found.append(f"less than {TOTAL_HOURS} hours of footage")
    return found + _unapproved(data) + split_problems(data)


def _unapproved(data: Benchmark) -> list[str]:
    used = {day.dataset for day in data.manifest.camera_days}
    return [
        f"terms of {dataset.name} not approved by anyone"
        for dataset in data.manifest.datasets
        if dataset.id in used and not dataset.approved_by
    ]


def _count(values) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


# --- Split ------------------------------------------------------------------


def split_problems(data: Benchmark) -> list[str]:
    days = data.manifest.camera_days
    found = [f"{day.id} has no split" for day in days if day.split is None and not day.development]
    splits = defaultdict(set)
    for day in days:
        for source in day.sources:
            splits[source].add("development" if day.development else day.split)
    found += [
        f"source {source} is in both splits"
        for source, seen in sorted(splits.items())
        if {"validation", "test"} <= seen
    ]
    found += [
        f"source {source} is in a development camera-day and the test split"
        for source, seen in sorted(splits.items())
        if {"development", "test"} <= seen
    ]
    days = data.benchmark_days
    if days and not found and len({day.split for day in days}) < 2:
        found.append("both splits need at least one camera-day")
    return found


def propose_split(data: Benchmark) -> dict[str, Split]:
    """Whole camera-days, balanced by question type, language and answerability.

    Days that share a source clip or a question stay together. All choices are compared, so
    the result does not depend on a random seed.
    """
    groups = _linked_days(data)
    if len(groups) < 2:
        raise NotReady("Two camera-days without a shared source or question are needed.")
    if len(groups) > MAX_GROUPS:
        raise NotReady(f"More than {MAX_GROUPS} independent groups of camera-days.")
    position = {day: i for i, group in enumerate(groups) for day in group}
    questions = [q for q in data.questions.values() if not data.is_development(q)]
    totals: Counter = Counter()
    per_group = [Counter() for _ in groups]
    for question in questions:
        for key in ("all", question.type, question.language, question.label.answerable):
            totals[key] += 1
            per_group[position[question.camera_days[0]]][key] += 1
    if not totals:
        raise NotReady("Write questions before splitting the camera-days.")

    def distance(choice: tuple[bool, ...]) -> tuple[float, tuple[bool, ...]]:
        error = 0.0
        for key, total in totals.items():
            inside = sum(c[key] for c, is_test in zip(per_group, choice, strict=True) if is_test)
            weight = 4 if key == "all" else 1
            error += weight * (inside / total - TEST_SHARE) ** 2
        return error, choice

    choices = (c for c in product((False, True), repeat=len(groups)) if any(c) and not all(c))
    best = min(choices, key=distance)
    return {day: "test" if best[i] else "validation" for day, i in sorted(position.items())}


def _linked_days(data: Benchmark) -> list[list[str]]:
    parent = {day.id: day.id for day in data.benchmark_days}

    def root(name: str) -> str:
        while parent[name] != name:
            name = parent[name]
        return name

    owner: dict[str, str] = {}
    for day in data.benchmark_days:
        for source in day.sources:
            parent[root(day.id)] = root(owner.setdefault(source, day.id))
    for question in data.questions.values():
        if data.is_development(question):
            continue
        for day in question.camera_days[1:]:
            parent[root(day)] = root(question.camera_days[0])
    groups = defaultdict(list)
    for name in sorted(parent):
        groups[root(name)].append(name)
    return sorted(groups.values())


# --- Freeze and export -------------------------------------------------------


def export_items(
    data: Benchmark, split: Split | Literal["development"], *, unreviewed: bool = False
) -> list[dict]:
    """Verified questions with absolute times, for R11 calibration, R16 and R17.

    `development` exports the pilot questions on development footage; their scores are
    never reported as validation or test results. With `unreviewed`, a development
    export also gives questions nobody reviewed yet, with their author's label, to try the
    system before the blind review. Validation and test always need verified questions.
    """
    if unreviewed and split != "development":
        raise NotReady("Unreviewed questions are only for the development split.")
    days = data.days

    def wanted(question: Question) -> bool:
        if split == "development":
            return data.is_development(question)
        return not data.is_development(question) and data.split_of(question) == split

    items = {item.question.id: item for item in verified(data)}
    if unreviewed:
        for question in data.questions.values():
            items.setdefault(question.id, VerifiedItem(question, question.label))
    reviewed = {item.question.id for item in verified(data)}
    exported = []
    for item in sorted(items.values(), key=lambda i: i.question.id):
        if wanted(item.question):
            exported.append(_item(item, days))
            if unreviewed:
                exported[-1]["reviewed"] = item.question.id in reviewed
    return exported


def _item(item: VerifiedItem, days: dict[str, CameraDay]) -> dict:
    question, label = item.question, item.label
    first = days[question.camera_days[0]]
    asked_at = question.asked_at or max(days[d].end for d in question.camera_days)

    def interval(span: Interval) -> dict:
        day = days[span.camera_day]
        return {
            "camera_day": day.id,
            "camera": day.camera,
            "start": day.absolute(span.start).isoformat(),
            "end": day.absolute(span.end).isoformat(),
        }

    return {
        "id": question.id,
        "camera_days": list(question.camera_days),
        "question": question.question,
        "language": question.language,
        "type": question.type,
        "difficulty": question.difficulty,
        "asked_at": first.absolute(asked_at).isoformat(),
        # Where and when to ask: the chat's camera and period choices (R17 `collect`).
        "cameras": [days[d].camera for d in question.camera_days],
        "period": {
            "start": min(days[d].absolute(days[d].start) for d in question.camera_days).isoformat(),
            "end": max(days[d].absolute(days[d].end) for d in question.camera_days).isoformat(),
        },
        "answerable": label.answerable,
        "value": label.value,
        "answer": label.answer,
        "facts": list(label.facts),
        "evidence": [interval(span) for span in label.evidence],
        "translation_of": question.translation_of,
    }


def fingerprint(data: Benchmark) -> str:
    days = [day.model_dump(mode="json") for day in data.manifest.camera_days if day.split == "test"]
    content = {"camera_days": days, "items": export_items(data, "test")}
    text = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def freeze(data: Benchmark, today: date | None = None) -> dict:
    """Fix the test split. Scores on it are reported once the lock is committed.

    A size below the specification does not block it, but the lock says so.
    """
    path = data.root / LOCK
    if path.exists():
        raise NotReady("The test split is already frozen.")
    open_states = {State.UNASSIGNED, State.TO_REVIEW, State.TO_RESOLVE}
    pending = [
        q.id
        for q in data.questions.values()
        if data.split_of(q) == "test" and state(data, q) in open_states
    ]
    blockers = [*data.problems, *_unapproved(data), *split_problems(data)]
    if pending:
        blockers.append(f"test questions not verified: {', '.join(pending)}")
    if not export_items(data, "test"):
        blockers.append("the test split has no verified question")
    if blockers:
        raise NotReady("Not ready to freeze:\n- " + "\n- ".join(blockers))
    lock = {
        "version": data.manifest.version,
        "frozen_on": (today or datetime.now(UTC).date()).isoformat(),
        "questions": len(export_items(data, "test")),
        "sha256": fingerprint(data),
        "agreement": agreement(data),
        "not_met": _missing(data, verified(data)),
    }
    path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    return lock


def frozen_problem(data: Benchmark) -> str | None:
    """A frozen test split must not change."""
    path: Path = data.root / LOCK
    if not path.exists():
        return None
    lock = json.loads(path.read_text(encoding="utf-8"))
    if lock["sha256"] == fingerprint(data):
        return None
    return f"the test split changed after it was frozen on {lock['frozen_on']}"
