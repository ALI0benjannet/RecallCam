"""P12 hierarchical summaries: captions and events -> 10 minutes -> hour -> day.

`plan_windows` decides the periods and their evidence without any model. `Summarizer`
asks the LLM for text, then rejects text whose clock times or digits are not in its input.
Periods follow the camera's local clock, so "14:00 to 16:00" matches whole summaries.
"""

import json
import logging
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from functools import cache
from pathlib import Path
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.processing_config import ModelSettings
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.inference.llm import ChatMessage, LLMReply

logger = logging.getLogger(__name__)

PROMPT_VERSION = "summary.v0.1"
PRODUCER_VERSION = "p12-summaries/0.1"
PROMPT_PATH = Path(__file__).resolve().parents[3] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"
LEVELS = (SummaryLevel.TEN_MINUTES, SummaryLevel.HOUR, SummaryLevel.DAY)
STATIC_MODEL = "rule:static-period"
LIST_MODEL = "rule:timeline-list"
MAX_INPUT_CHARS = 24_000
MAX_SUMMARY_CHARS = 1_500

_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
_NUMBER = re.compile(r"\d+")


class SummaryInputError(ValueError):
    """Upstream records are missing or inconsistent."""


class TextLLM(Protocol):
    model: str

    def chat(self, messages: list[ChatMessage]) -> LLMReply: ...


@dataclass(frozen=True)
class SummaryInputs:
    """Final records of one recording and revision, from P06, P08, P09 and P11."""

    timezone: str  # IANA zone of the camera
    chunks: Sequence[Chunk]
    selections: Sequence[FrameSelection]
    captions: Sequence[Caption]
    events: Sequence[Event] = ()
    tracks: Sequence[Track] = ()


@dataclass
class Window:
    """One summary to write. Lower levels hold sources, higher levels hold children."""

    summary_id: UUID
    level: SummaryLevel
    span: TimeRange
    chunk_ids: list[str]
    unchanged: int  # chunks without a caption because the scene did not change
    captions: list[Caption] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    static_selections: list[FrameSelection] = field(default_factory=list)
    children: list["Window"] = field(default_factory=list)

    @property
    def static(self) -> bool:
        if self.children:
            return all(child.static for child in self.children)
        return bool(self.static_selections)


# --- planning --------------------------------------------------------------


def clock_windows(
    start: datetime, end: datetime, level: SummaryLevel, zone: ZoneInfo
) -> Iterator[tuple[datetime, datetime]]:
    """Local clock periods of this level that cover [start, end)."""
    cursor = start
    while cursor < end:
        local = cursor.astimezone(zone)
        if level == SummaryLevel.DAY:
            low = datetime.combine(local.date(), time(), zone)
            high = datetime.combine(local.date() + timedelta(days=1), time(), zone)
        else:
            minutes = 10 if level == SummaryLevel.TEN_MINUTES else 60
            past = timedelta(
                minutes=local.minute % minutes,
                seconds=local.second,
                microseconds=local.microsecond,
            )
            low = cursor.astimezone(UTC) - past
            high = low + timedelta(minutes=minutes)
        yield low, high
        cursor = high.astimezone(UTC)


def plan_windows(inputs: SummaryInputs, levels: Sequence[SummaryLevel] = LEVELS) -> list[Window]:
    """Every summary of the recording, children before parents, in a stable order."""
    if not levels or list(levels) != list(LEVELS[: len(levels)]):
        raise ValueError("Levels start at ten minutes and cannot skip one.")
    chunks = _checked_chunks(inputs)
    zone = ZoneInfo(inputs.timezone)
    start, end = chunks[0].t_start_abs, max(c.t_end_abs for c in chunks)
    origin = start - timedelta(seconds=chunks[0].t_start)

    def window(level: SummaryLevel, low: datetime, high: datetime, **content) -> Window:
        low, high = max(low, start).astimezone(zone), min(high, end).astimezone(zone)
        revision = chunks[0].index_revision_id
        return Window(
            summary_id=uuid5(
                NAMESPACE_URL, f"{revision}/{level.value}/{low.astimezone(UTC).isoformat()}"
            ),
            level=level,
            span=TimeRange(
                t_start=_seconds(low, origin),
                t_end=_seconds(high, origin),
                t_start_abs=low,
                t_end_abs=high,
            ),
            **content,
        )

    planned: list[Window] = []
    below: list[Window] = []
    for level in levels:
        current = []
        for low, high in clock_windows(start, end, level, zone):
            if level == SummaryLevel.TEN_MINUTES:
                content = _sources(inputs, chunks, low, high)
            else:
                content = _children([w for w in below if low <= w.span.t_start_abs < high])
            if content:
                current.append(window(level, low, high, **content))
        planned += current
        below = current
    return planned


def _seconds(moment: datetime, origin: datetime) -> float:
    return (moment.astimezone(UTC) - origin.astimezone(UTC)).total_seconds()


def _checked_chunks(inputs: SummaryInputs) -> list[Chunk]:
    chunks = sorted(inputs.chunks, key=lambda c: c.t_start)
    if not chunks:
        raise SummaryInputError("A summary needs the recording's final chunks.")
    if any(c.boundary_status != "final" for c in chunks):
        raise SummaryInputError("Chunk boundaries are still provisional.")
    records = [*chunks, *inputs.selections, *inputs.captions, *inputs.events, *inputs.tracks]
    if len({(r.video_id, r.camera_id, r.index_revision_id) for r in records}) != 1:
        raise SummaryInputError("Inputs must share one recording, camera and revision.")
    known = {c.chunk_id for c in chunks}
    captioned = {c.chunk_id for c in inputs.captions}
    selected = {s.chunk_id: s for s in inputs.selections}
    used = captioned | selected.keys() | {i for e in inputs.events for i in e.chunk_ids}
    if not used <= known:
        raise SummaryInputError("A source refers to an unknown chunk.")
    for chunk_id in known - captioned:
        selection = selected.get(chunk_id)
        if selection is None or selection.activity_status != "static":
            # Summarizing around a missing caption would hide activity.
            raise SummaryInputError(f"Chunk {chunk_id} has neither a caption nor a static reason.")
    return chunks


def _sources(inputs: SummaryInputs, chunks: list[Chunk], low: datetime, high: datetime) -> dict:
    """Evidence of one ten-minute period.

    Overlapping chunks belong to the period holding their midpoint and events to the one
    holding their start, so nothing is told twice across neighbouring summaries.
    """
    own = [
        c.chunk_id
        for c in chunks
        if low <= c.t_start_abs + timedelta(seconds=(c.t_end - c.t_start) / 2) < high
    ]
    captions = sorted(
        (c for c in inputs.captions if c.chunk_id in own), key=lambda c: (c.t_start, c.chunk_id)
    )
    events = _by_time(e for e in inputs.events if low <= e.t_abs < high)
    if not own and not events:
        return {}
    captioned = {c.chunk_id for c in captions}
    quiet = [s for s in inputs.selections if s.chunk_id in own and s.chunk_id not in captioned]
    static = []
    if not captions and not events:
        if any(s.event_ids or s.reused_caption_id for s in quiet):
            # Not quiet after all: keep the linked events rather than call the period static.
            events = _by_time(e for e in inputs.events if set(e.chunk_ids) & set(own))
            if not events:
                raise SummaryInputError("A skipped chunk refers to a missing event or caption.")
        else:
            static = sorted(quiet, key=lambda s: s.chunk_id)
    linked = [e.chunk_ids[0] for e in events if not set(e.chunk_ids) & set(own)]
    return {
        "chunk_ids": sorted({*own, *linked}),
        "unchanged": len(quiet),
        "captions": captions,
        "events": events,
        "static_selections": static,
    }


def _children(children: list[Window]) -> dict:
    if not children:
        return {}
    return {
        "chunk_ids": sorted({c for child in children for c in child.chunk_ids}),
        "unchanged": sum(child.unchanged for child in children),
        "events": _by_time(e for child in children for e in child.events),
        "children": children,
    }


def _by_time(events: Iterator[Event]) -> list[Event]:
    return sorted({e.event_id: e for e in events}.values(), key=lambda e: (e.t, str(e.event_id)))


# --- writing ---------------------------------------------------------------


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


class Summarizer:
    def __init__(
        self,
        llm: TextLLM,
        settings: ModelSettings,
        tracks: Sequence[Track] = (),
        *,
        max_input_chars: int = MAX_INPUT_CHARS,
    ) -> None:
        # The job froze these values. Another model or prompt needs a new job.
        if settings.prompt_version != PROMPT_VERSION:
            raise ValueError(f"The job needs prompt {settings.prompt_version}, not this version.")
        if settings.model_id != llm.model:
            raise ValueError("The configured LLM is not the one captured by the job.")
        self.llm = llm
        self.settings = settings
        self.subjects = {t.track_id: _subject(t) for t in tracks}
        self.max_input_chars = max_input_chars

    def summarize(self, window: Window, written: Mapping[UUID, Summary]) -> Summary:
        """`written` holds the summaries already produced, including this window's children."""
        children = [written[child.summary_id] for child in window.children]
        prompt, version = PROMPT_VERSION, self.settings.model_version
        if window.static:
            text, model, version = _static_text(window), STATIC_MODEL, PRODUCER_VERSION
        elif len(children) == 1:
            # A period with a single part says nothing more than that part.
            only = children[0]
            text, model = only.text, only.model
            version, prompt = only.model_version, only.prompt_version
        else:
            text, generated = self._write(window, self._timeline(window, children))
            model = self.settings.model_id if generated else LIST_MODEL
            version = version if generated else PRODUCER_VERSION
        source = window.captions or window.events or window.static_selections
        first = source[0] if source else children[0]
        return Summary(
            producer_version=PRODUCER_VERSION,
            video_id=first.video_id,
            camera_id=first.camera_id,
            index_revision_id=first.index_revision_id,
            **{name: getattr(window.span, name) for name in TimeRange.model_fields},
            level=window.level,
            child_chunk_ids=window.chunk_ids,
            caption_ids=[c.caption_id for c in window.captions],
            event_ids=[e.event_id for e in window.events],
            child_summary_ids=[c.summary_id for c in children],
            static_selections=window.static_selections,
            prompt_version=prompt,
            summary_id=window.summary_id,
            text=text,
            model=model,
            model_version=version,
        )

    def _timeline(self, window: Window, children: list[Summary]) -> list[dict]:
        if children:
            return [
                {"from": _clock(c.t_start_abs), "to": _clock(c.t_end_abs), "summary": c.text}
                for c in children
            ]
        zone = window.span.t_start_abs.tzinfo
        entries = [
            (c.t_start, {"time": _clock(c.t_start_abs.astimezone(zone)), "seen": c.text})
            for c in window.captions
        ]
        for event in window.events:
            entry = {
                "time": _clock(event.t_abs.astimezone(zone)),
                "event": event.event_type.value,
            }
            if event.t_end_abs:
                entry["until"] = _clock(event.t_end_abs.astimezone(zone))
            if subject := self.subjects.get(event.track_id):
                entry["subject"] = subject
            entries.append((event.t, entry))
        return [entry for _, entry in sorted(entries, key=lambda item: item[0])]

    def _write(self, window: Window, timeline: list[dict]) -> tuple[str, bool]:
        """Return the text and whether the LLM wrote it."""
        facts = {
            "level": window.level.value,
            "date": window.span.t_start_abs.date().isoformat(),
            "from": _clock(window.span.t_start_abs),
            "to": _clock(window.span.t_end_abs),
            "event_counts": _counts(window),
            "segments_unchanged": window.unchanged,
            "segments_total": len(window.chunk_ids),
        }
        parts = self._split(timeline)
        if len(parts) > 1:  # too long for one request: summarize parts, then their texts
            condensed = []
            for part in parts:
                scope = {"level": "PART", "from": _first_time(part), "to": _last_time(part)}
                text = self._ask(scope, part) or _listing({}, part)
                condensed.append({"from": scope["from"], "to": scope["to"], "summary": text})
            timeline = condensed
        text = self._ask(facts, timeline)
        if text is not None:
            return text, True
        # Temperature is zero, so retrying the job would fail the same way forever.
        logger.warning("Summary %s uses the plain timeline list.", window.summary_id)
        return _listing(facts["event_counts"], timeline), False

    def _split(self, timeline: list[dict]) -> list[list[dict]]:
        parts: list[list[dict]] = [[]]
        size = 0
        for entry in timeline:
            length = len(json.dumps(entry, ensure_ascii=False))
            if parts[-1] and size + length > self.max_input_chars:
                parts.append([])
                size = 0
            parts[-1].append(entry)
            size += length
        return parts

    def _ask(self, facts: dict, timeline: list[dict]) -> str | None:
        """One attempt and one correction. LLM service errors stop the stage instead."""
        source = json.dumps({**facts, "timeline": timeline}, ensure_ascii=False)
        messages = [ChatMessage("system", system_prompt()), ChatMessage("user", source)]
        for _ in range(2):
            text = " ".join(self.llm.chat(messages).text.split())
            problem = unsupported(text, source)
            if problem is None:
                return text
            messages += [ChatMessage("assistant", text), ChatMessage("user", problem)]
        return None


def unsupported(text: str, source: str) -> str | None:
    """Say which times or digits of `text` are absent from `source`, or None."""
    if not text:
        return "The summary is empty."
    if len(text) > MAX_SUMMARY_CHARS:
        return f"The summary is too long. Stay under {MAX_SUMMARY_CHARS} characters."
    known_times = set()
    for hour, minute, second in _TIME.findall(source):
        known_times.add((int(hour), minute, ""))
        known_times.add((int(hour), minute, second))
    wrong = sorted(
        {
            ":".join(filter(None, (hour, minute, second)))
            for hour, minute, second in _TIME.findall(text)
            if (int(hour), minute, second) not in known_times
        }
    )
    known_numbers = {int(n) for n in _NUMBER.findall(_TIME.sub(" ", source))}
    wrong += sorted(
        {n for n in _NUMBER.findall(_TIME.sub(" ", text)) if int(n) not in known_numbers}
    )
    if wrong:
        return f"These values are not in the data: {', '.join(wrong)}. Use only given values."
    return None


def _clock(moment: datetime) -> str:
    return moment.strftime("%H:%M:%S")


def _first_time(part: list[dict]) -> str:
    return part[0].get("time") or part[0]["from"]


def _last_time(part: list[dict]) -> str:
    return part[-1].get("time") or part[-1]["to"]


def _counts(window: Window) -> dict[str, int]:
    return dict(sorted(Counter(e.event_type.value for e in window.events).items()))


def _subject(track: Track) -> str:
    """Visible attributes only, as recorded by P08."""
    seen = track.attributes
    words = [f"{seen.colour.value} {track.object_class.value}" if seen.colour else None]
    if words[0] is None:
        words[0] = track.object_class.value
    if seen.upper_colour:
        words.append(f"{seen.upper_colour.value} top")
    if seen.lower_colour:
        words.append(f"{seen.lower_colour.value} bottoms")
    for item in seen.carried:
        colour = f"{item.colour.value} " if item.colour else ""
        words.append(f"carrying a {colour}{item.object_class.value}")
    return ", ".join(words)


def _static_text(window: Window) -> str:
    start, end = _clock(window.span.t_start_abs), _clock(window.span.t_end_abs)
    return (
        f"From {start} to {end}, no scene change was detected in the "
        f"{len(window.chunk_ids)} recorded segments. They were not described in detail, "
        "so this is not proof that nothing happened."
    )


def _listing(counts: Mapping[str, int], timeline: list[dict]) -> str:
    """Faithful fallback: recorded facts in time order, without generated wording."""
    text = "Recorded observations."
    if counts:
        text += " Events: " + ", ".join(f"{n} {kind}" for kind, n in counts.items()) + "."
    for index, entry in enumerate(timeline):
        when = entry.get("time") or f"{entry['from']} to {entry['to']}"
        what = entry.get("seen") or entry.get("summary")
        if what is None:
            what = " ".join(filter(None, (entry["event"], entry.get("subject"))))
        line = f" {when}: {what.rstrip('.')}."
        if len(text) + len(line) > MAX_SUMMARY_CHARS - 40:
            return f"{text} {len(timeline) - index} more entries not listed."
        text += line
    return text
