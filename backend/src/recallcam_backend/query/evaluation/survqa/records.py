"""SurvQA files: what the annotators write, read into checked records.

Annotators edit CSV files in a spreadsheet, one file each, so that five people never edit the
same file. Every problem is collected with its file and line instead of stopping at the first.
"""

import csv
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from recallcam_backend.query.planner.planner import detect_language
from recallcam_backend.query.planner.sensitive import find_sensitive

Split = Literal["validation", "test"]
LABEL_COLUMNS = ["answerable", "value", "answer", "facts", "evidence"]
QUESTION_COLUMNS = [
    *("id", "camera_days", "language", "type", "difficulty", "question"),
    *LABEL_COLUMNS,
    *("origin", "translation_of", "asked_at", "note"),
]
REVIEW_COLUMNS = [
    *("id", "camera_days", "language", "type", "question"),
    *LABEL_COLUMNS,
    "note",
]
RESOLUTION_COLUMNS = ["id", "decision", "same_answer", *LABEL_COLUMNS, "decided_by", "note"]
EVIDENCE = re.compile(r"(\S+)\s+(\d{1,2}:\d{2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2}:\d{2})")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Dataset(Record):
    id: str = Field(min_length=1)
    name: str
    source: str  # URL where the terms were read
    licence: str | None  # None: the source states none
    terms: str  # what it means for the team
    checked_on: date
    approved_by: str | None = None  # the person who accepts these terms for the team


class CameraDay(Record):
    """One continuous timeline of one camera, at most 24 hours (specification M1)."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    camera: str = Field(min_length=1)
    dataset: str
    timezone: str
    start: datetime  # local clock, without offset
    end: datetime
    simulated_timeline: bool
    sources: list[str] = Field(min_length=1)  # source clips, to keep splits apart
    split: Split | None = None
    # Development footage (outside the specification target): pilot and tuning only,
    # never split, counted or frozen.
    development: bool = False

    @model_validator(mode="after")
    def valid_period(self) -> Self:
        if self.development and self.split is not None:
            raise ValueError("a development camera-day has no split")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("timezone must be an IANA name such as Africa/Tunis") from error
        if self.start.tzinfo or self.end.tzinfo:
            raise ValueError("start and end are local times, without an offset")
        if not timedelta(0) < self.end - self.start <= timedelta(hours=24):
            raise ValueError("a camera-day lasts more than 0 and at most 24 hours")
        return self

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600

    def at(self, clock: str) -> datetime:
        """A clock time of this day. A time before the start belongs to the next date."""
        moment = datetime.combine(self.start.date(), time.fromisoformat(clock.zfill(8)))
        return moment if moment >= self.start else moment + timedelta(days=1)

    def absolute(self, local: datetime) -> datetime:
        return local.replace(tzinfo=ZoneInfo(self.timezone))


class Manifest(Record):
    version: str
    annotators: list[str] = Field(min_length=2)
    datasets: list[Dataset]
    camera_days: list[CameraDay]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        for name in ("datasets", "camera_days"):
            ids = [item.id for item in getattr(self, name)]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name}: duplicate id")
        known = {d.id for d in self.datasets}
        if unknown := {d.dataset for d in self.camera_days} - known:
            raise ValueError(f"unknown dataset: {', '.join(sorted(unknown))}")
        return self


@dataclass(frozen=True)
class Interval:
    camera_day: str
    start: datetime  # local clock
    end: datetime


@dataclass(frozen=True)
class Label:
    """One annotator's answer. Nothing to find in the footage means `answerable` is False."""

    answerable: bool
    value: int | bool | None = None  # count (Q2) or yes/no (Q6)
    answer: str = ""
    facts: tuple[str, ...] = ()  # what a good free-text answer must say
    evidence: tuple[Interval, ...] = ()


@dataclass(frozen=True)
class Question:
    id: str
    author: str
    camera_days: tuple[str, ...]
    language: str
    type: str
    difficulty: str
    question: str
    label: Label
    origin: str
    translation_of: str | None
    asked_at: datetime | None
    note: str


@dataclass(frozen=True)
class Review:
    question_id: str
    reviewer: str
    question: str  # the wording that was reviewed
    label: Label | None  # None: not done yet


@dataclass(frozen=True)
class Resolution:
    question_id: str
    decision: str  # author, reviewer, new or drop
    same_answer: bool | None
    label: Label | None
    decided_by: frozenset[str]


@dataclass
class Benchmark:
    root: Path
    manifest: Manifest
    questions: dict[str, Question] = field(default_factory=dict)
    reviews: dict[str, Review] = field(default_factory=dict)
    resolutions: dict[str, Resolution] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def days(self) -> dict[str, CameraDay]:
        return {day.id: day for day in self.manifest.camera_days}

    def split_of(self, question: Question) -> Split | None:
        return self.days[question.camera_days[0]].split

    @property
    def benchmark_days(self) -> list[CameraDay]:
        """Camera-days that count for the specification and the splits."""
        return [day for day in self.manifest.camera_days if not day.development]

    def is_development(self, question: Question) -> bool:
        return self.days[question.camera_days[0]].development


# --- CSV --------------------------------------------------------------------


def read_rows(path: Path, columns: list[str]) -> Iterator[tuple[int, dict[str, str]]]:
    """UTF-8 CSV with commas, or semicolons as saved by a French spreadsheet."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        header = file.readline()
        file.seek(0)
        reader = csv.DictReader(file, delimiter=";" if header.count(";") > 3 else ",")
        if missing := set(columns) - set(reader.fieldnames or ()):
            raise ValueError(f"missing columns: {', '.join(sorted(missing))}")
        for row in reader:
            clean = {name: (row.get(name) or "").strip() for name in columns}
            if any(clean.values()):
                yield reader.line_num, clean


def write_rows(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    """The byte-order mark makes Excel read French and Arabic correctly."""
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


# --- Reading ----------------------------------------------------------------


def load(root: Path) -> Benchmark:
    raw = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    data = Benchmark(root, Manifest.model_validate(raw))
    for name in data.manifest.annotators:
        _each(data, root / "questions" / f"{name}.csv", QUESTION_COLUMNS, _question(data, name))
    for name in data.manifest.annotators:
        _each(data, root / "reviews" / f"{name}.csv", REVIEW_COLUMNS, _review(data, name))
    _each(data, root / "resolutions.csv", RESOLUTION_COLUMNS, _resolution(data))
    for folder in ("questions", "reviews"):
        for path in sorted((root / folder).glob("*.csv")):
            if path.stem not in data.manifest.annotators:
                data.problems.append(f"{folder}/{path.name}: not an annotator in manifest.json")
    for question in data.questions.values():
        if question.translation_of:
            _check_translation(data, question)
    return data


def _each(
    data: Benchmark, path: Path, columns: list[str], read: Callable[[dict[str, str]], None]
) -> None:
    name = path.relative_to(data.root).as_posix()
    if not path.exists():
        return
    try:
        for line, row in read_rows(path, columns):
            try:
                read(row)
            except (ValueError, ValidationError) as error:
                data.problems.append(f"{name}:{line} {row['id'] or '(no id)'}: {error}")
    except (ValueError, csv.Error) as error:
        data.problems.append(f"{name}: {error}")


def _question(data: Benchmark, author: str) -> Callable[[dict[str, str]], None]:
    def read(row: dict[str, str]) -> None:
        if not re.fullmatch(rf"{re.escape(author)}-\d{{3}}", row["id"]):
            raise ValueError(f"id must look like {author}-001")
        if row["id"] in data.questions:
            raise ValueError("duplicate id")
        days = tuple(row["camera_days"].split())
        if not days or len(set(days)) != len(days) or set(days) - data.days.keys():
            raise ValueError("camera_days must list known camera-days, separated by spaces")
        if len({(data.days[d].split, data.days[d].development) for d in days}) > 1:
            raise ValueError("camera_days belong to different splits or mix development days")
        _choice(row, "language", "en", "fr", "ar")
        _choice(row, "type", "Q1", "Q2", "Q3", "Q4", "Q5", "Q6")
        _choice(row, "difficulty", "single_hop", "multi_hop", "long_range")
        _choice(row, "origin", "manual", "template", "paraphrase")
        if row["type"] == "Q5" and len({data.days[d].camera for d in days}) < 2:
            raise ValueError("Q5 follows someone across at least two cameras")
        text = row["question"]
        if not text:
            raise ValueError("question is empty")
        if found := find_sensitive(text):
            raise ValueError(f"refused by the sensitive filter ({found.category.value})")
        if (row["language"] == "ar") != (detect_language(text) == "ar"):
            raise ValueError("the question is not written in the given language")
        same = (q for q in data.questions.values() if q.camera_days == days)
        if any(_plain(q.question) == _plain(text) for q in same):
            raise ValueError("the same question already exists for these camera-days")
        asked_at = None
        if row["asked_at"]:
            asked_at = datetime.fromisoformat(row["asked_at"])
            if asked_at.tzinfo:
                raise ValueError("asked_at is a local time, without an offset")
        data.questions[row["id"]] = Question(
            id=row["id"],
            author=author,
            camera_days=days,
            language=row["language"],
            type=row["type"],
            difficulty=row["difficulty"],
            question=text,
            label=read_label(row, row["type"], days, data.days),
            origin=row["origin"],
            translation_of=row["translation_of"] or None,
            asked_at=asked_at,
            note=row["note"],
        )

    return read


def _review(data: Benchmark, reviewer: str) -> Callable[[dict[str, str]], None]:
    def read(row: dict[str, str]) -> None:
        question = _known(data, row)
        if question.author == reviewer:
            raise ValueError("nobody reviews their own question")
        if question.id in data.reviews:
            raise ValueError("this question already has a review")
        if row["question"] != question.question:
            raise ValueError("the question changed after it was assigned: review it again")
        label = None
        if any(row[c] for c in LABEL_COLUMNS):
            label = read_label(row, question.type, question.camera_days, data.days)
        data.reviews[question.id] = Review(question.id, reviewer, row["question"], label)

    return read


def _resolution(data: Benchmark) -> Callable[[dict[str, str]], None]:
    def read(row: dict[str, str]) -> None:
        question = _known(data, row)
        review = data.reviews.get(question.id)
        if review is None or review.label is None:
            raise ValueError("resolve a question after its review")
        if question.id in data.resolutions:
            raise ValueError("duplicate resolution")
        _choice(row, "decision", "author", "reviewer", "new", "drop")
        people = frozenset(row["decided_by"].split())
        if not {question.author, review.reviewer} <= people:
            raise ValueError(f"decided_by must name {question.author} and {review.reviewer}")
        label = None
        if row["decision"] == "new":
            label = read_label(row, question.type, question.camera_days, data.days)
        elif any(row[c] for c in LABEL_COLUMNS):
            raise ValueError("label columns are only for the decision 'new'")
        same = _yes_no(row, "same_answer") if row["same_answer"] else None
        data.resolutions[question.id] = Resolution(
            question.id, row["decision"], same, label, people
        )

    return read


def read_label(
    row: dict[str, str], kind: str, asked_days: tuple[str, ...], days: dict[str, CameraDay]
) -> Label:
    if not _yes_no(row, "answerable"):
        if any(row[c] for c in LABEL_COLUMNS[1:]):
            raise ValueError("an unanswerable question has no value, answer, facts or evidence")
        return Label(answerable=False)
    evidence = tuple(_intervals(row["evidence"], asked_days, days))
    if not evidence:
        raise ValueError("an answerable question needs evidence")
    if not row["answer"]:
        raise ValueError("write the answer as a sentence")
    value: int | bool | None = None
    if kind == "Q2":
        if not row["value"].isdecimal() or int(row["value"]) < 1:
            raise ValueError("value must be the count; a count of zero is unanswerable")
        value = int(row["value"])
    elif kind == "Q6":
        value = _yes_no(row, "value")
    elif row["value"]:
        raise ValueError("value is only for Q2 (count) and Q6 (yes or no)")
    facts = tuple(fact.strip() for fact in row["facts"].split("|") if fact.strip())
    if kind == "Q3" and not facts:
        raise ValueError("a summary needs its key facts, separated by |")
    if kind == "Q5" and any(a.start > b.start for a, b in pairwise(evidence)):
        raise ValueError("Q5 evidence lists the sightings in order of time")
    return Label(True, value, row["answer"], facts, evidence)


def _intervals(
    text: str, asked_days: tuple[str, ...], days: dict[str, CameraDay]
) -> Iterator[Interval]:
    for part in filter(None, (p.strip() for p in text.split(";"))):
        match = EVIDENCE.fullmatch(part)
        if not match:
            raise ValueError(f"evidence '{part}' must look like: entrance-01 10:00:20-10:00:31")
        name, first, last = match.groups()
        if name not in asked_days:
            raise ValueError(f"evidence uses {name}, which is not in camera_days")
        day = days[name]
        start, end = day.at(first), day.at(last)
        if end <= start:
            raise ValueError(f"evidence '{part}' ends before it starts")
        if end > day.end:
            raise ValueError(f"evidence '{part}' is outside the camera-day")
        yield Interval(name, start, end)


def _check_translation(data: Benchmark, question: Question) -> None:
    original = data.questions.get(question.translation_of or "")
    if original is None or original.translation_of:
        problem = "translation_of must name an original question"
    elif original.language == question.language:
        problem = "a translation has another language"
    elif (original.type, original.camera_days) != (question.type, question.camera_days):
        problem = "a translation keeps the type and camera-days"
    else:
        return
    data.problems.append(f"questions/{question.author}.csv {question.id}: {problem}")


def _known(data: Benchmark, row: dict[str, str]) -> Question:
    if row["id"] not in data.questions:
        raise ValueError("unknown or invalid question")
    return data.questions[row["id"]]


def _choice(row: dict[str, str], column: str, *values: str) -> None:
    if row[column] not in values:
        raise ValueError(f"{column} must be one of: {', '.join(values)}")


def _yes_no(row: dict[str, str], column: str) -> bool:
    _choice(row, column, "yes", "no")
    return row[column] == "yes"


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))
