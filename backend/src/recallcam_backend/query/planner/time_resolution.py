"""Deterministic resolution of time expressions against a camera-day clock (R02).

English, French and Arabic:

- days: today, yesterday, the day before yesterday, a weekday (most recent one,
  today included), a date ("15/12", "15 décembre", "December 15"), this week and
  last week;
- day parts: morning 06–12, afternoon 12–18, evening 18–24, night 22–06;
- clock times: after/before a time, around/at a time (±15 minutes), between two
  times, also across midnight or days ("entre hier 22h et ce matin 6h");
- months: this month, last month, a named month ("en novembre", "in March 2026",
  "في ديسمبر"), the most recent one when no year is given;
- years: this year, last year, a year after a word ("en 2025", "in 2025", "في 2025");
- trailing durations: last 2 hours, les 30 dernières minutes, آخر 3 ساعات.

A follow-up question may set `reference_day`, the day of the previous plan, so
"et l'après-midi ?" after "hier matin" means yesterday afternoon. Unknown
expressions return None so the planner asks the user to rephrase instead of
guessing. Dates are read day/month.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from recallcam_shared.contracts.query import QueryTimeRange

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
AROUND_MINUTES = 15
MAX_OVERNIGHT_HOURS = 12  # "between 22h and 6h" crosses midnight; "16h and 14h" does not

BEFORE_YESTERDAY = (
    r"\bavant[- ]?hier\b|\bday\s+before\s+yesterday\b|أول\s*أمس|اول\s*امس|قبل\s*أمس|قبل\s*امس"
)
YESTERDAY = r"\b(?:hier|yesterday)\b|أمس|امس|البارحة?"  # Tunisian "البارح"
TODAY = r"\b(?:aujourd ?hui|today)\b|اليوم"
THIS_PART = r"\b(?:ce|cet|cette|this)\s+(?:matin|apres[- ]midi|soir|morning|afternoon|evening)\b"
LAST_WEEK = r"\b(?:last\s+week|semaine\s+(?:derniere|passee))\b|الأسبوع\s*الماضي|الاسبوع\s*الماضي"
# "pendant l'enregistrement", "during the recording", "طوال التسجيل": the whole period of
# the footage asked about, not a time of day. The planner then uses the period chosen in the
# interface instead of refusing (`WHOLE_RECORDING` is matched on normalized text).
WHOLE_RECORDING = re.compile(
    r"\b(?:pendant|durant|dans|sur|tout\s+au\s+long\s+d)\s+(?:tout\s+|toute\s+)?(?:l\s+|la\s+|le\s+)?"
    r"(?:enregistrement|video|sequence|periode\s+(?:choisie|selectionnee)|toute\s+la\s+periode)\b"
    r"|\b(?:during|in|throughout|over|across)\s+(?:the\s+)?(?:whole\s+|entire\s+)?"
    r"(?:recording|video|footage|clip|selected\s+period|chosen\s+period)\b"
    r"|\b(?:the\s+)?(?:whole|entire)\s+(?:recording|video|footage|period)\b"
    r"|(?:خلال|طوال|طيلة|في|على\s*مدى)\s*(?:كامل\s*|كل\s*)?(?:التسجيل|الفيديو|المقطع|الفترة\s*المختارة)"
)
LAST_MONTH = (
    r"\b(?:last\s+month|mois\s+(?:dernier|passe))\b" r"|الشهر\s*الماضي|الشهر\s*(?:اللي|الي)\s*فات"
)
LAST_YEAR = (
    r"\b(?:last\s+year|annee\s+(?:derniere|passee))\b"
    r"|(?:العام|السنة|العام\s*اللي|السنة\s*اللي)\s*(?:الماضي|الماضية|فات|فاتت)"
)
THIS_YEAR = r"\b(?:this\s+year|cette\s+annee)\b|(?:هذا\s*العام|هذه\s*السنة|العام\s*هذا|السنة\s*هذي)"
# A year needs a word before it ("en 2025", "in 2025", "في 2025"): a bare number is no time.
YEAR_ONLY = re.compile(
    r"(?:\b(?:en|in|during|durant|pendant|year|annee)\s+|(?:في|خلال|عام|سنة)\s*)(20\d\d|19\d\d)\b"
)
THIS_MONTH = r"\b(?:this\s+month|ce\s+mois(?:[- ]ci)?)\b|هذا\s*الشهر|الشهر\s*هذا"
THIS_WEEK = r"\b(?:this\s+week|cette\s+semaine)\b|هذا\s*الأسبوع|هذا\s*الاسبوع"
LAST_NIGHT = r"\b(?:last\s+night|nuit\s+derniere)\b|ليلة\s*(?:أمس|امس)|(?:أمس|امس|البارحة)\s*ليلا"
THIS_NIGHT = r"\bcette\s+nuit\b|الليلة"
NIGHT = r"\b(?:night|nuit)\b|الليل|ليلا"
DAY_PARTS = (
    (r"\b(?:matin(?:ee)?|morning)\b|الصباح|صباحا", 6, 12),
    (r"\b(?:apres[- ]midi|afternoon)\b|بعد\s*(?:ال)?ظهر|العصر", 12, 18),  # بعد ظهر أمس
    (r"\b(?:soir(?:ee)?|evening|tonight)\b|المساء|مساء", 18, 24),
)
WEEKDAYS = (
    r"\b(?:monday|lundi)\b|(?:يوم\s*)?(?:الإثنين|الاثنين)",
    r"\b(?:tuesday|mardi)\b|(?:يوم\s*)?الثلاثاء",
    r"\b(?:wednesday|mercredi)\b|(?:يوم\s*)?(?:الأربعاء|الاربعاء)",
    r"\b(?:thursday|jeudi)\b|(?:يوم\s*)?الخميس",
    r"\b(?:friday|vendredi)\b|يوم\s*الجمعة",
    r"\b(?:saturday|samedi)\b|(?:يوم\s*)?السبت",
    r"\b(?:sunday|dimanche)\b|(?:يوم\s*)?(?:الأحد|الاحد)",  # bare "أحد" means "anyone"
)
MONTHS = {
    1: ("january", "janvier", "يناير", "جانفي"),
    2: ("february", "fevrier", "فبراير", "فيفري"),
    3: ("march", "mars", "مارس"),
    4: ("april", "avril", "أبريل", "ابريل", "افريل"),
    5: ("may", "mai", "مايو", "ماي"),
    6: ("june", "juin", "يونيو", "جوان"),
    7: ("july", "juillet", "يوليو", "جويلية"),
    8: ("august", "aout", "أغسطس", "اغسطس", "أوت", "اوت"),
    9: ("september", "septembre", "سبتمبر"),
    10: ("october", "octobre", "أكتوبر", "اكتوبر"),
    11: ("november", "novembre", "نوفمبر"),
    12: ("december", "decembre", "ديسمبر"),
}
MONTH_NAMES = {name: number for number, names in MONTHS.items() for name in names}
MONTH = "|".join(sorted(MONTH_NAMES, key=len, reverse=True))
# A month without a day needs a word before it ("en mai", "in May", "في ماي"), so "may" or
# "mars" inside a sentence is not read as a month.
MONTH_ONLY = re.compile(
    rf"(?:\b(?:en|in|during|durant|pendant|au|month\s+of)\s+|(?:في|خلال)\s*|(?<!\w)شهر\s*)"
    rf"(?:(?:le\s+)?mois\s+d(?:e|u)?\s*|شهر\s*)?({MONTH})(?!\w)(?:\s+(\d{{4}}))?"
)
NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?\b")
NAMED_DATE = re.compile(rf"\b(\d{{1,2}})\s+({MONTH})(?:\s+(\d{{4}}))?|\b({MONTH})\s+(\d{{1,2}})\b")

CLOCK = r"(\d{1,2})(?:\s*(?:h|:|ه)\s*(\d{2})?(?::(\d{2}))?)?\s*(am|pm)?"
MARKED_CLOCK = r"(\d{1,2})(?:\s*(?:h|:)\s*(\d{2})?(?::(\d{2}))?\s*(am|pm)?|\s*(am|pm))"
LEAD = r"(?:la\s+|الساعة\s*|at\s+)?"
BETWEEN = re.compile(
    r"(?:\bentre\b|\bbetween\b|\bfrom\b|\bde\b|بين|من)\s+(.+?)\s+"
    r"(?:\bet\b|\band\b|\bto\b|\ba\b|و|الى|إلى|حتى)\s*(.+)"
)
AFTER = re.compile(rf"(?:\bapres\b|\bafter\b|\bdepuis\b|\bsince\b|بعد)\s*{LEAD}{CLOCK}")
BEFORE = re.compile(rf"(?:\bavant\b|\bbefore\b|\buntil\b|\bjusqu ?a\b|قبل)\s*{LEAD}{CLOCK}")
AROUND = re.compile(
    rf"(?:\bvers\b|\baround\b|\babout\b|\bat\b|\ba\b|حوالي|حوالى)\s+{MARKED_CLOCK}"
    rf"|(?:عند\s+)?الساعة\s*{CLOCK}"
)
ANY_CLOCK = re.compile(rf"{MARKED_CLOCK}|الساعة\s*{CLOCK}|^\s*{CLOCK}\s*$")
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
    reference_day: date | None = None  # day of the previous plan, for follow-up questions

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


def _clock(hour: str, minute: str | None, second: str | None, meridiem: str | None) -> time | None:
    h, m, sec = int(hour), int(minute or 0), int(second or 0)
    if meridiem == "pm" and h < 12:
        h += 12
    elif meridiem == "am" and h == 12:
        h = 0
    if h > 24 or m > 59 or sec > 59 or (h == 24 and (m or sec)):
        return None
    return time(0, m, sec) if h == 24 else time(h, m, sec)


def _first_clock(groups: tuple, sizes: tuple[int, ...]) -> time | None:
    """Read the first filled clock among alternatives of 5 (MARKED_CLOCK) or 4 (CLOCK) groups:
    hour, minute, second and one or two am/pm markers."""
    index = 0
    for size in sizes:
        chunk = groups[index : index + size]
        index += size
        if chunk[0] is not None:
            meridiem = chunk[3] if size == 4 else (chunk[3] or chunk[4])
            return _clock(chunk[0], chunk[1], chunk[2], meridiem)
    return None


def _at(day: date, hour: int | time, zone: ZoneInfo) -> datetime:
    if isinstance(hour, int):
        day, hour = (day + timedelta(days=hour // 24)), time(hour % 24)
    return datetime.combine(day, hour, tzinfo=zone)


def _explicit_day(text: str, today: date) -> date | None:
    if re.search(BEFORE_YESTERDAY, text):
        return today - timedelta(days=2)
    if re.search(YESTERDAY, text):
        return today - timedelta(days=1)
    if re.search(TODAY, text) or re.search(THIS_PART, text):
        return today
    for weekday, pattern in enumerate(WEEKDAYS):
        if re.search(pattern, text):
            return today - timedelta(days=(today.weekday() - weekday) % 7)
    return _date(text, today)


def _date(text: str, today: date) -> date | None:
    day = month = year = None
    if match := NUMERIC_DATE.search(text):
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    elif match := NAMED_DATE.search(text):
        if match.group(1):
            day, month, year = int(match.group(1)), MONTH_NAMES[match.group(2)], match.group(3)
        else:
            day, month, year = int(match.group(5)), MONTH_NAMES[match.group(4)], None
    if day is None:
        return None
    if year is not None:
        full = int(year) + (2000 if len(year) == 2 else 0)
        candidates = [full]
    else:
        candidates = [today.year, today.year - 1]  # a date without year is never in the future
    for candidate in candidates:
        try:
            value = date(candidate, month, day)
        except ValueError:
            return None
        if year is not None or value <= today:
            return value
    return None


def _daily_detail(text: str) -> bool:
    return bool(
        ANY_CLOCK.search(text)
        or AFTER.search(text)
        or BEFORE.search(text)
        or BETWEEN.search(text)
        or _part(text)
    )


def _month_after(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1)


def _month_before(first: date) -> date:
    return date(first.year - (first.month == 1), (first.month - 2) % 12 + 1, 1)


def _part(text: str) -> tuple[int, int] | None:
    for pattern, first, last in DAY_PARTS:
        if re.search(pattern, text):
            return first, last
    if re.search(NIGHT, text) or re.search(THIS_NIGHT, text):
        return 22, 30
    return None


def _point(segment: str, day: date, zone: ZoneInfo, *, end: bool) -> datetime | None:
    """One side of a "between" range: its clock, else its day part, else its day."""
    if match := ANY_CLOCK.search(segment):
        value = _first_clock(match.groups(), (5, 4, 4))
        return None if value is None else _at(day, value, zone)
    part = _part(segment)
    if part:
        return _at(day, part[1] if end else part[0], zone)
    return _at(day, 24 if end else 0, zone)


def resolve_time_expression(expression: str, context: TimeContext) -> QueryTimeRange | None:
    text = normalize(expression)
    zone = ZoneInfo(context.timezone)
    now = context.now.astimezone(zone)
    today = now.date()
    result = _resolve(text, now, today, context.reference_day, zone)
    if result is None:
        return None
    return _range(*result, context.timezone, expression)


def _resolve(text, now, today, reference, zone) -> tuple[datetime, datetime] | None:
    for pattern in LAST:
        if match := pattern.search(text):
            amount, unit = int(match.group(1)), match.group(2)
            if amount == 0:
                return None
            minutes = unit.startswith(("min", "دقي"))
            return now - (timedelta(minutes=amount) if minutes else timedelta(hours=amount)), now

    monday = today - timedelta(days=today.weekday())
    if re.search(LAST_WEEK, text):
        return _at(monday - timedelta(days=7), 0, zone), _at(monday, 0, zone)
    if re.search(THIS_WEEK, text):
        return _at(monday, 0, zone), _at(monday + timedelta(days=7), 0, zone)

    first = today.replace(day=1)
    explicit = _explicit_day(text, today)
    last_year, this_year = re.search(LAST_YEAR, text), re.search(THIS_YEAR, text)
    if explicit and last_year and not re.search(r"\b(?:19|20)\d\d\b", text):
        try:  # "le 15 mars de l'année dernière"
            explicit = explicit.replace(year=today.year - 1)
        except ValueError:  # 29 February
            return None
    month_match = None if explicit else MONTH_ONLY.search(text)
    year_match = None if (explicit or month_match) else YEAR_ONLY.search(text)
    years = not (explicit or month_match) and (last_year or this_year or year_match)
    if years and _daily_detail(text):  # "en 2025 après 18h" is every evening: not one range
        return None
    if years and last_year:
        return _at(date(today.year - 1, 1, 1), 0, zone), _at(date(today.year, 1, 1), 0, zone)
    if years and this_year:
        return _at(date(today.year, 1, 1), 0, zone), _at(date(today.year + 1, 1, 1), 0, zone)
    if year_match:
        year = int(year_match.group(1))
        return _at(date(year, 1, 1), 0, zone), _at(date(year + 1, 1, 1), 0, zone)
    if re.search(LAST_MONTH, text) or re.search(THIS_MONTH, text) or month_match:
        if _daily_detail(text):  # "en novembre après 18h" is every evening: not one range
            return None
    if re.search(LAST_MONTH, text):
        return _at(_month_before(first), 0, zone), _at(first, 0, zone)
    if re.search(THIS_MONTH, text):
        return _at(first, 0, zone), _at(_month_after(first), 0, zone)
    if match := month_match:
        month = MONTH_NAMES[match.group(1)]
        year = int(match.group(2)) if match.group(2) else today.year
        if last_year and not match.group(2):  # "en mars de l'année dernière"
            year = today.year - 1
        elif not match.group(2) and month > today.month:  # never in the future
            year -= 1
        start = date(year, month, 1)
        return _at(start, 0, zone), _at(_month_after(start), 0, zone)
    day = explicit or reference or today

    if match := BETWEEN.search(text):
        first, second = match.group(1), match.group(2)
        if ANY_CLOCK.search(first) or ANY_CLOCK.search(second) or _part(first) or _part(second):
            first_day = _explicit_day(first, today)
            second_day = _explicit_day(second, today)
            start = _point(first, first_day or second_day or day, zone, end=False)
            end = _point(second, second_day or first_day or day, zone, end=True)
            if start is None or end is None:
                return None
            if end <= start and second_day is None:  # "22h et 6h du matin": crosses midnight
                end += timedelta(days=1)
                if end - start > timedelta(hours=MAX_OVERNIGHT_HOURS):
                    return None
            return start, end

    if re.search(LAST_NIGHT, text):
        return _at(today - timedelta(days=1), 22, zone), _at(today, 6, zone)
    if explicit is None and re.search(THIS_NIGHT, text):
        night = today - timedelta(days=1) if now.hour < 12 else today
        return _at(night, 22, zone), _at(night, 30, zone)

    start, end = _at(day, 0, zone), _at(day, 24, zone)
    matched = explicit is not None
    if part := _part(text):
        start, end, matched = _at(day, part[0], zone), _at(day, part[1], zone), True

    bounded = False
    if match := AFTER.search(text):
        bound = _clock(*match.groups())
        if bound is None:
            return None
        start, matched, bounded = max(start, _at(day, bound, zone)), True, True
    if match := BEFORE.search(text):
        bound = _clock(*match.groups())
        if bound is None:
            return None
        end, matched, bounded = min(end, _at(day, bound, zone)), True, True

    if match := AROUND.search(text):
        if bounded:  # "بعد الساعة 18" is a bound, not "around 18:00"
            return start, end
        moment = _first_clock(match.groups(), (5, 4))
        if moment is None:
            return None
        centre = _at(day, moment, zone)
        span = timedelta(minutes=AROUND_MINUTES)
        return centre - span, centre + span

    if not matched and (match := re.fullmatch(rf"\s*{MARKED_CLOCK}\s*", text)):
        # A clock time alone ("22:05:15", copied without its "at"): around that time. A bare
        # number ("5") is not a time.
        moment = _first_clock(match.groups(), (5,))
        if moment is None:
            return None
        centre = _at(day, moment, zone)
        span = timedelta(minutes=AROUND_MINUTES)
        return centre - span, centre + span
    if not matched:
        return None
    return start, end


def _range(start: datetime, end: datetime, zone: str, expression: str) -> QueryTimeRange | None:
    if end <= start:
        return None
    return QueryTimeRange(
        t_start_abs=start, t_end_abs=end, timezone=zone, expression=expression.strip()
    )
