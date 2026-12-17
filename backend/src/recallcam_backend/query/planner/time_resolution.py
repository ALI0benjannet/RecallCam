"""Deterministic resolution of time expressions against a camera-day clock (R02).

Supports English, French and Arabic day words (today, yesterday), day parts
(morning, afternoon, evening), clock bounds (after 18h, before 9:30, between 14h
and 16h) and trailing durations (last 2 hours). Unknown expressions return None
so the planner can ask the user to rephrase instead of guessing.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from recallcam_shared.contracts.query import QueryTimeRange

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

YESTERDAY = r"\b(?:hier|yesterday)\b|أمس|امس|البارحة"
TODAY = r"\b(?:aujourd ?hui|today)\b|اليوم"
DAY_PARTS = (
    (r"\b(?:matin(?:ee)?|morning)\b|الصباح|صباحا", 6, 12),
    (r"\b(?:apres[- ]midi|afternoon)\b|بعد الظهر|العصر", 12, 18),
    (r"\b(?:soir(?:ee)?|evening|tonight)\b|المساء|مساء", 18, 24),
)
CLOCK = r"(\d{1,2})(?:\s*(?:h|:|ه)\s*(\d{2})?)?\s*(am|pm)?"
LEAD = r"(?:la\s+|الساعة\s*|at\s+)?"
BETWEEN = re.compile(
    rf"(?:\bentre\b|\bbetween\b|\bfrom\b|\bde\b|بين|من)\s*{LEAD}{CLOCK}\s*"
    rf"(?:\bet\b|\band\b|\bto\b|\ba\b|و|الى|إلى|حتى)\s*{LEAD}{CLOCK}"
)
AFTER = re.compile(rf"(?:\bapres\b|\bafter\b|\bdepuis\b|\bsince\b|بعد)\s*{LEAD}{CLOCK}")
BEFORE = re.compile(rf"(?:\bavant\b|\bbefore\b|\buntil\b|\bjusqu ?a\b|قبل)\s*{LEAD}{CLOCK}")
UNIT = r"(hours?|heures?|h|minutes?|mins?|ساعات|ساعة|دقائق|دقيقة)"
LAST = (
    re.compile(rf"\b(?:last|past)\s+(\d+)\s*{UNIT}"),
    re.compile(rf"(\d+)\s*(?:dernieres?|derniers?)\s*{UNIT}"),
    re.compile(rf"(?:آخر|اخر)\s*(\d+)\s*{UNIT}"),
)


@dataclass(frozen=True)
class TimeContext:
    now: datetime
    timezone: str

    def __post_init__(self) -> None:
        if self.now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        ZoneInfo(self.timezone)


def _unaccent(char: str) -> str:
    base = unicodedata.normalize("NFKD", char)[0]
    return base if "a" <= base <= "z" else char


def normalize(text: str) -> str:
    """Lowercase, Western digits and unaccented Latin letters; Arabic letters unchanged."""
    lowered = text.translate(ARABIC_DIGITS).lower()
    return re.sub(r"[’'`]", " ", "".join(_unaccent(c) for c in lowered))


def _clock(hour: str, minute: str | None, meridiem: str | None) -> time | None:
    h, m = int(hour), int(minute or 0)
    if meridiem == "pm" and h < 12:
        h += 12
    elif meridiem == "am" and h == 12:
        h = 0
    if h > 24 or m > 59 or (h == 24 and m):
        return None
    return time(0, m) if h == 24 else time(h, m)


def _at(day: date, hour: int | time, zone: ZoneInfo) -> datetime:
    if isinstance(hour, int):
        day, hour = (day + timedelta(days=hour // 24)), time(hour % 24)
    return datetime.combine(day, hour, tzinfo=zone)


def resolve_time_expression(expression: str, context: TimeContext) -> QueryTimeRange | None:
    text = normalize(expression)
    zone = ZoneInfo(context.timezone)
    now = context.now.astimezone(zone)

    for pattern in LAST:
        if match := pattern.search(text):
            amount, unit = int(match.group(1)), match.group(2)
            minutes = unit.startswith(("min", "دقي"))
            span = timedelta(minutes=amount) if minutes else timedelta(hours=amount)
            if amount == 0:
                return None
            return _range(now - span, now, context.timezone, expression)

    day = now.date() - timedelta(days=1) if re.search(YESTERDAY, text) else now.date()
    has_day = bool(re.search(YESTERDAY, text) or re.search(TODAY, text))
    start, end = _at(day, 0, zone), _at(day, 24, zone)
    matched = has_day

    for pattern, first, last in DAY_PARTS:
        if re.search(pattern, text):
            start, end, matched = _at(day, first, zone), _at(day, last, zone), True
            break

    if match := BETWEEN.search(text):
        low, high = _clock(*match.groups()[:3]), _clock(*match.groups()[3:])
        if low is None or high is None:
            return None
        start, end, matched = _at(day, low, zone), _at(day, high, zone), True
    else:
        if match := AFTER.search(text):
            bound = _clock(*match.groups())
            if bound is None:
                return None
            start, matched = max(start, _at(day, bound, zone)), True
        if match := BEFORE.search(text):
            bound = _clock(*match.groups())
            if bound is None:
                return None
            end, matched = min(end, _at(day, bound, zone)), True

    if not matched:
        return None
    return _range(start, end, context.timezone, expression)


def _range(start: datetime, end: datetime, zone: str, expression: str) -> QueryTimeRange | None:
    if end <= start:
        return None
    return QueryTimeRange(
        t_start_abs=start, t_end_abs=end, timezone=zone, expression=expression.strip()
    )
