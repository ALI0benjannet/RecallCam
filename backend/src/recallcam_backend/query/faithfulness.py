"""R11 citation checker: every sentence of an answer against the clips it cites.

Deterministic and without a model. It proves that clips, times, dates and numbers come from
the cited evidence or from SQL. It cannot prove that the wording describes the clip.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, tzinfo
from itertools import pairwise
from uuid import UUID

from recallcam_backend.query.planner import find_sensitive
from recallcam_backend.query.planner.time_resolution import YESTERDAY, normalize
from recallcam_shared.contracts.answer import CITATION_MARKER, Citation
from recallcam_shared.contracts.query import QueryPlan, QuestionType, Retriever

_MARKER_GROUP = re.compile(r"\[\s*(c\d+(?:\s*[,;]\s*c\d+)+)\s*\]")
_LATE_MARKERS = re.compile(r"\s*([.!?؟]+)\s*((?:\[c\d+\]\s*)+)")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?؟])\s+")
_YES_NO = re.compile(r"^(?:yes|no|oui|non|نعم|لا)\s*[.!]$", re.IGNORECASE)
_INTERNAL = re.compile(r"\b[a-zA-Z]+(?:_[a-zA-Z]+)+\b")  # sql_count, query_events, NOT_FOUND
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)

# The patterns below run on normalize()d text: lowercase, unaccented, Western digits.
_ISO_TIME = re.compile(
    r"(\d{4}-\d{2}-\d{2})t(\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(?:z|[+-]\d{2}:\d{2})?"
)
_CLOCK = re.compile(
    r"(?<![\d:])(?:"
    r"(?P<h1>\d{1,2}):(?P<m1>\d{2})(?::(?P<s1>\d{2}))?(?:\s*(?P<p1>[ap])m\b)?"
    r"|(?P<h2>\d{1,2})\s*h\s*(?P<m2>\d{2})(?:\s*(?:min|mn|m|:)\s*(?P<s2>\d{2})\s*s?)?(?:\s*(?P<p2>[ap])m\b)?"
    r"|(?P<h3>\d{1,2})\s*(?:h|heures?)\b(?:\s*(?P<p3>[ap])m\b)?"
    r"|(?P<h4>\d{1,2})\s*(?P<p4>[ap])m\b"
    r")(?![\d:])"
)
_AFTERNOON = re.compile(
    r"(?<=\d)(\s*h)?\s*(?:de l apres[- ]midi|du soir|in the (?:afternoon|evening)"
    r"|مساء|ظهرا|عصرا|بعد الظهر)"
)
_FACING = re.compile(r"\b(?:en face|face a|faces? (?:the|a|an|each))\b")
_RANGE_WORD = re.compile(
    r"(?:\b(?:after|before|since|until|apres|avant|depuis|jusqu a|a partir de)"
    r"|بعد|قبل|منذ|حتى)\s*(?:الساعة\s*)?$"
)
_RANGE_START = re.compile(r"(?:\b(?:between|from|entre|de)|بين|من)\s*(?:الساعة\s*)?$")
_MAX_RANGE_GAP = 25  # characters from the first time of a period to the second
_MONTHS = (
    ("january", "janvier", "يناير", "جانفي"),
    ("february", "fevrier", "فبراير", "فيفري"),
    ("march", "mars", "مارس"),
    ("april", "avril", "أبريل", "ابريل", "أفريل", "افريل"),
    ("may", "mai", "مايو", "ماي"),
    ("june", "juin", "يونيو", "جوان"),
    ("july", "juillet", "يوليو", "جويلية"),
    ("august", "aout", "أغسطس", "اغسطس", "أوت", "اوت"),
    ("september", "septembre", "سبتمبر"),
    ("october", "octobre", "أكتوبر", "اكتوبر"),
    ("november", "novembre", "نوفمبر"),
    ("december", "decembre", "ديسمبر"),
)
_MONTH_NUMBER = {name: number for number, names in enumerate(_MONTHS, 1) for name in names}
_MONTH = "|".join(sorted(_MONTH_NUMBER, key=len, reverse=True))
_DATES = (
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b"),
    re.compile(r"\b(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})\b"),
    re.compile(
        rf"\b(?P<d>\d{{1,2}})(?:er|st|nd|rd|th)?\s+(?:of\s+)?(?P<name>{_MONTH})\b"
        r"(?:\s+(?P<y>\d{4})\b)?"
    ),
    re.compile(
        rf"\b(?P<name>{_MONTH})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?!\s*[:h])"
        r"(?:,?\s+(?P<y>\d{4})\b)?"
    ),
)
_NUMBER_WORDS = {
    word: value
    for value, words in {
        # "one" is left out: "une", "one" and "واحد" are mostly articles.
        2: "two twice deux مرتان مرتين اثنان اثنين اثنتان اثنتين إثنان إثنين",
        3: "three trois ثلاثة ثلاث",
        4: "four quatre أربعة أربع اربعة اربع",
        5: "five cinq خمسة خمس",
        6: "six ستة ست",
        7: "seven sept سبعة سبع",
        8: "eight huit ثمانية ثماني ثمان",
        9: "nine neuf تسعة تسع",
        10: "ten dix عشرة عشر",
        11: "eleven onze",
        12: "twelve douze dozen",
        13: "thirteen treize",
        14: "fourteen quatorze",
        15: "fifteen quinze",
        16: "sixteen seize",
        20: "twenty vingt عشرون عشرين",
        30: "thirty trente ثلاثون ثلاثين",
        40: "forty quarante أربعون أربعين",
        50: "fifty cinquante خمسون خمسين",
    }.items()
    for word in words.split()
}
_WORD = re.compile(r"[^\W\d_]+")
_ABSENCE = re.compile(
    r"\b(?:no one|nobody|nothing|none|never|no (?!longer\b)[a-z]+"
    r"|aucune?|personne ne?|rien|jamais)\b"
    r"|(?<!\w)(?:لا أحد|لا احد|لا يوجد|لا توجد|لم|لن)(?!\w)"
)
_FRENCH = set("le la les une des du est ete dans avec et sur vers puis qui au aux sont".split())
_ENGLISH = set("the is was were with and of at in on then who to has from an".split())
_ARABIC_PREFIX = re.compile(r"^[وف]?(?:بال|كال|ال|لل|ب|ل|ك)?")


@dataclass(frozen=True)
class CountFact:
    """One SQL count and the clips returned with it."""

    value: int
    evidence_ids: frozenset[str]
    refined: bool = False  # by a line, a zone or chosen tracks: more exact than the plan's own


@dataclass(frozen=True)
class Facts:
    """What an answer may rely on."""

    plan: QueryPlan
    evidence: Mapping[str, Citation]
    counts: Sequence[CountFact] = ()
    plan_count: int | None = None  # SQL count of the question itself
    # R10 observations and tracking records (P08, P09) by clip id
    notes: Mapping[str, Sequence[str]] = field(default_factory=dict)
    cameras: Mapping[UUID, str] = field(default_factory=dict)
    areas: Sequence[str] = ()  # names of lines and zones
    zone: tzinfo | None = None  # clock shown to the user


@dataclass(frozen=True)
class Review:
    problems: list[str]
    supported: str | None  # publishable text once uncited sentences are removed


@dataclass(frozen=True)
class _Sentence:
    line: int
    raw: str
    body: str


def tidy(text: str) -> str:
    """Canonical markers: "[c1, c2]" -> "[c1][c2]" and "Entered. [c1]" -> "Entered [c1]."."""
    text = _MARKER_GROUP.sub(
        lambda match: "".join(f"[{cid}]" for cid in re.findall(r"c\d+", match.group(1))), text
    )
    text = re.sub(r"\b([ap])\.\s?m\.", r"\1m", text, flags=re.IGNORECASE)

    text = re.sub(r"(\][.!?؟])(?=\w)", r"\1 ", text)

    def move(match: re.Match) -> str:
        markers = re.sub(r"\s+", "", match.group(2))
        return f" {markers}{match.group(1)} "

    lines = (_LATE_MARKERS.sub(move, line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def review(text: str, facts: Facts) -> Review:
    """Check `tidy` text. No problem means it can be shown as it is."""
    sentences = _sentences(text)
    if not sentences:
        return Review(["The answer is empty."], None)
    problems, uncited, kept = [], [], []
    for sentence in sentences:
        cited = list(dict.fromkeys(CITATION_MARKER.findall(sentence.body)))
        if not cited:
            uncited.append(f'No citation: "{_short(sentence.body)}".')
            continue
        kept.append(sentence)
        problems += [
            f'{problem} In: "{_short(sentence.body)}".'
            for problem in _sentence_problems(sentence.body, cited, facts)
        ]
    remaining = _join(kept)
    whole = [] if not kept else _answer_problems(remaining, facts)
    supported = remaining if kept and not problems and not whole else None
    # A removed sentence may have carried the count or the language, so check both texts.
    if uncited and not whole:
        whole = _answer_problems(text, facts)
    return Review([*uncited, *problems, *whole], supported)


def segment_ok(text: str, facts: Facts) -> bool:
    """A piece of a streamed answer may be shown before the answer is complete.

    Every sentence must cite clips and pass the per-sentence checks, in the asked language.
    Checks on the whole answer (the stated count) still run on the final text.
    """
    sentences = _sentences(text)
    if not sentences:
        return False
    for sentence in sentences:
        cited = list(dict.fromkeys(CITATION_MARKER.findall(sentence.body)))
        if not cited or _sentence_problems(sentence.body, cited, facts):
            return False
    return _in_language(normalize(CITATION_MARKER.sub(" ", text)), facts.plan.language)


def _sentences(text: str) -> list[_Sentence]:
    found = []
    for number, line in enumerate(text.splitlines()):
        bullet = _BULLET.match(line)
        prefix = bullet.group(0) if bullet else ""
        pending = ""
        for part in _SENTENCE_END.split(line[len(prefix) :]):
            part = f"{pending} {part}".strip()
            pending = ""
            if not re.search(r"\w", part):
                continue
            if _YES_NO.match(part):  # "Yes." belongs to the statement that follows
                pending = part
                continue
            found.append(_Sentence(number, prefix + part, part))
            prefix = ""
        if pending:
            found.append(_Sentence(number, prefix + pending, pending))
    return found


def _join(sentences: list[_Sentence]) -> str:
    lines: dict[int, list[str]] = {}
    for sentence in sentences:
        lines.setdefault(sentence.line, []).append(sentence.raw)
    return "\n".join(" ".join(parts) for parts in lines.values())


def _short(text: str) -> str:
    return text if len(text) <= 80 else text[:77] + "..."


def _sentence_problems(body: str, cited: list[str], facts: Facts) -> list[str]:
    unknown = [cid for cid in cited if cid not in facts.evidence]
    if unknown:
        return [f"Unknown evidence ids: {', '.join(unknown)}."]
    clips = [facts.evidence[cid] for cid in cited]
    if all(clip.verified is False for clip in clips):
        return ["Inspection found that these clips do not answer the question."]
    if unread := [clip.id for clip in clips if not _shows_something(clip, facts)]:
        return [
            f"Nothing describes {', '.join(unread)}: looking similar to the question is not "
            "a proof. Cite described clips only, or reply NOT_FOUND."
        ]

    plain = CITATION_MARKER.sub(" ", body)
    if _UUID.search(plain):
        return ["Do not write internal identifiers."]
    problems = []
    if is_sensitive(plain):
        problems.append("Protected attributes, faces and identities must not be mentioned.")

    texts = [clip.caption or "" for clip in clips]
    texts += [note for cid in cited for note in facts.notes.get(cid, ())]
    source = " . ".join(normalize(text) for text in texts)
    said = normalize(plain)
    if _ABSENCE.search(said) and not _ABSENCE.search(source):
        problems.append("A clip cannot show that something did not happen.")

    # Names of cameras, lines and zones may hold numbers ("Entrance 2"): labels, not claims.
    names = {facts.cameras.get(clip.clip.camera_id) for clip in clips} | {*facts.areas}
    for name in sorted(filter(None, names), key=len, reverse=True):
        said, source = whole_name(name).sub(" ", said), whole_name(name).sub(" ", source)

    if (internal := _INTERNAL.search(said)) and internal[0] not in source:
        problems.append(f"Do not write internal names such as {internal[0]}.")

    said = _clock_text(said)
    times, dates, numbers = _values(said)
    known_times, _, known_numbers = _values(source)
    wrong = _wrong_times(said, times, clips, known_times, facts)
    wrong += _wrong_dates(dates, clips, facts)
    asked = facts.plan.time_range and facts.plan.time_range.expression
    if re.search(YESTERDAY, said) and not re.search(YESTERDAY, normalize(asked or "")):
        wrong.append("yesterday")
    allowed = set(known_numbers) | {
        count.value
        for count in facts.counts
        if not count.evidence_ids or count.evidence_ids & set(cited)
    }
    wrong += [str(number) for number in numbers if number not in allowed]
    if wrong:
        problems.append(f"Not found in the cited clips or counts: {', '.join(wrong)}.")
    return problems


def _shows_something(clip: Citation, facts: Facts) -> bool:
    """A clip found only by image similarity has no text, event or inspection to rely on."""
    return bool(
        clip.caption
        or clip.verified
        or facts.notes.get(clip.id)
        or Retriever.SQL_EVENTS in clip.found_by
    )


def _answer_problems(text: str, facts: Facts) -> list[str]:
    problems = []
    plain = normalize(CITATION_MARKER.sub(" ", text))
    if not _in_language(plain, facts.plan.language):
        problems.append(f"Write the whole answer in language '{facts.plan.language}'.")
    if facts.plan.question_type == QuestionType.COUNTING:
        own = facts.plan_count is None
        expected = {count.value for count in facts.counts if own or count.refined}
        if facts.plan_count is not None:
            expected.add(facts.plan_count)
        if not expected:
            problems.append("No event count is available. Call query_events first.")
        elif 1 not in expected and not expected & stated_numbers(text):
            stated = " or ".join(map(str, sorted(expected)))
            if facts.plan_count is not None:
                problems.append(f"State the event count: {stated}.")
            else:  # the model chose what to count: it may not be what the question asks
                problems.append(
                    f"The events counted: {stated}. State this number only if those events are "
                    "exactly what is asked, person and action included. Otherwise the answer "
                    "is NOT_FOUND."
                )
    return problems


# --- values ----------------------------------------------------------------


def whole_name(name: str) -> re.Pattern[str]:
    """The name of a camera, a line or a zone in `normalize` text. A bare number is kept: it
    could be a count."""
    if not _WORD.search(name):
        return re.compile(r"(?!)")
    return re.compile(rf"(?<!\w){re.escape(normalize(name))}(?!\w)")


def stated_numbers(text: str) -> set[float]:
    """Numbers of an answer in digits or in words, without its times, dates and markers."""
    return set(_values(normalize(CITATION_MARKER.sub(" ", text)))[2])


Clock = tuple[int, int, int | None]


def _clock_text(text: str) -> str:
    return _ISO_TIME.sub(r"\1 \2", _AFTERNOON.sub(r"\1 pm", text))


def _values(text: str) -> tuple[list[tuple[Clock, int]], list[dict], list[float]]:
    """Times with their position, dates, and the other numbers of normalized text."""
    text = _ISO_TIME.sub(r"\1 \2", text)
    dates = []
    for pattern in _DATES:
        for match in pattern.finditer(text):
            groups = match.groupdict()
            month = _MONTH_NUMBER.get(groups.get("name")) or int(groups["m"])
            year = int(groups["y"]) if groups.get("y") else None
            dates.append({"day": int(groups["d"]), "month": month, "year": year, "raw": match[0]})
        text = pattern.sub(lambda match: " " * len(match[0]), text)

    times = []
    for match in _CLOCK.finditer(text):
        groups = match.groupdict()
        hour = int(groups["h1"] or groups["h2"] or groups["h3"] or groups["h4"])
        minute = int(groups["m1"] or groups["m2"] or 0)
        second = groups["s1"] or groups["s2"]
        half = groups["p1"] or groups["p2"] or groups["p3"] or groups["p4"]
        if half:
            hour = hour % 12 + (12 if half == "p" else 0)
        clock = (0 if hour == 24 else hour, minute, int(second) if second else None)
        times.append((clock, match.start()))
    text = _CLOCK.sub(" ", text)

    numbers = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", text)]
    for word in _WORD.findall(text):
        value = _NUMBER_WORDS.get(word)
        if value is None and word[0] in "وبفل":
            value = _NUMBER_WORDS.get(word[1:])
        if value is not None:
            numbers.append(value)
    return times, dates, [int(n) if float(n).is_integer() else n for n in numbers]


def _wrong_times(
    said: str,
    times: list[tuple[Clock, int]],
    clips: list[Citation],
    from_text: list[tuple[Clock, int]],
    facts: Facts,
) -> list[str]:
    known = {clock for clock, _ in from_text}
    for clip in clips:
        for moment in (clip.t_start_abs, clip.t_end_abs):
            local = moment.astimezone(facts.zone) if facts.zone else moment
            known.add((local.hour, local.minute, local.second))
    bounds = set()
    if window := facts.plan.time_range:
        for moment in (window.t_start_abs, window.t_end_abs):
            local = moment.astimezone(facts.zone) if facts.zone else moment
            bounds.add((local.hour, local.minute, local.second))
    both = bounds and all(any(_same(clock, b) for clock, _ in times) for b in bounds)
    # The plan's period may be shorter than the one in the question: it stops with the
    # recording. Restating the user's own words ("between 22:00 and 22:09") stays right.
    asked = bounds | {clock for clock, _ in _values(_clock_text(normalize(facts.plan.question)))[0]}
    ranges = _range_positions(said, [position for _, position in times])

    wrong = []
    for clock, position in times:
        if any(_same(clock, other) for other in known):
            continue
        # The asked period may be restated, but not given as the time of an observation.
        if both and any(_same(clock, b) for b in bounds):
            continue
        as_range = position in ranges or _RANGE_WORD.search(said[:position])
        if as_range and any(_same(clock, a) for a in asked):
            continue
        hour, minute, second = clock
        wrong.append(f"{hour:02}:{minute:02}" + ("" if second is None else f":{second:02}"))
    return wrong


def _range_positions(said: str, positions: list[int]) -> set[int]:
    """Where the times written as a period start: "between X and Y", "de X à Y"."""
    found = set()
    for first, second in pairwise(positions):
        if second - first <= _MAX_RANGE_GAP and _RANGE_START.search(said[:first]):
            found |= {first, second}
    return found


def _same(said: Clock, known: Clock) -> bool:
    """A time may be shortened to the minute, never made more precise than its source."""
    if said[:2] != known[:2]:
        return False
    return said[2] is None or said[2] == known[2] or (said[2] == 0 and known[2] is None)


def _wrong_dates(dates: list[dict], clips: list[Citation], facts: Facts) -> list[str]:
    def local(moment) -> date:
        return (moment.astimezone(facts.zone) if facts.zone else moment).date()

    def matches(said: dict, day: date) -> bool:
        if said["year"] not in (None, day.year):
            return False
        return (said["day"], said["month"]) == (day.day, day.month)

    known = {local(m) for clip in clips for m in (clip.t_start_abs, clip.t_end_abs)}
    if window := facts.plan.time_range:
        bounds = {local(window.t_start_abs), local(window.t_end_abs)}
        if all(any(matches(said, day) for said in dates) for day in bounds):
            known |= bounds
    return [said["raw"] for said in dates if not any(matches(said, day) for day in known)]


# --- language and protected attributes -------------------------------------


def _in_language(text: str, language: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:  # a bare number or time ("6") reads the same in every language
        return any(c.isdigit() for c in text)
    arabic = sum("؀" <= c <= "ۿ" for c in letters) / len(letters)
    if language == "ar":
        return arabic > 0.5
    if arabic > 0.3:
        return False
    words = re.findall(r"[a-z]+", text)
    french, english = (sum(w in known for w in words) for known in (_FRENCH, _ENGLISH))
    own, other = (french, english) if language == "fr" else (english, french)
    return other < 2 or other <= 2 * own


def is_sensitive(text: str) -> bool:
    """R02 filter for generated text.

    The query filter matches Arabic fragments inside words, which is right for questions but
    would reject ordinary descriptions: "متوجه" (heading to) contains "وجه" (face). Here a
    term must start the word. "حامل" means "carrying" far more often than "pregnant".
    """
    latin = _FACING.sub(" ", re.sub(r"[؀-ۿ]+", " ", normalize(text)))
    if find_sensitive(latin):
        return True
    words = re.findall(r"[ء-ي]+", text)
    for index, word in enumerate(words):
        if word.removeprefix("ال").startswith("حامل"):
            continue
        following = words[index + 1] if index + 1 < len(words) else ""
        for start in {word, _ARABIC_PREFIX.sub("", word)}:
            for phrase in (start, f"{start} {following}"):
                match = find_sensitive(phrase) if start else None
                if match and phrase.startswith(match.term):
                    return True
    return False
