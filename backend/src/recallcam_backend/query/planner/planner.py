"""R02 query planner: question -> validated QueryPlan or explicit QueryRejection.

The LLM only proposes structure and copies time words. Time resolution, camera
scope and the sensitive-attribute filter are deterministic and run here. The LLM
client is injected: the HTTP adapter belongs to R08; tests use a scripted fake.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationError

from recallcam_backend.query.planner.sensitive import REJECTION_MESSAGES, find_sensitive
from recallcam_backend.query.planner.time_resolution import (
    BEFORE_YESTERDAY,
    TODAY,
    WHOLE_RECORDING,
    YESTERDAY,
    TimeContext,
    normalize,
    resolve_time_expression,
)
from recallcam_shared.contracts.common import Contract, NonEmptyStr
from recallcam_shared.contracts.enums import EventType, ObjectClass
from recallcam_shared.contracts.query import (
    CARRIED_CLASSES,
    Aggregation,
    QueryErrorCode,
    QueryPlan,
    QueryRejection,
    QueryTimeRange,
    QuestionType,
    SubjectFilter,
)

PROMPT_VERSION = "query_planner.v0.3"
PRODUCER_VERSION = "r02-planner/0.3.3"
PROMPT_PATH = Path(__file__).resolve().parents[5] / "configs" / "prompts" / f"{PROMPT_VERSION}.md"

MESSAGES = {
    QueryErrorCode.UNRESOLVED_TIME: {
        "en": "I could not understand the time in your question. Try 'today after 18:00' "
        "or 'between 14:00 and 16:00'.",
        "fr": "Je n'ai pas compris la période demandée. Essayez « aujourd'hui après 18h » "
        "ou « entre 14h et 16h ».",
        "ar": "لم أفهم الفترة الزمنية في سؤالك. جرّب «اليوم بعد الساعة 18» أو «بين 14 و16».",
    },
    QueryErrorCode.UNKNOWN_CAMERA: {
        "en": "The question refers to a camera you cannot access or that does not exist.",
        "fr": "La question mentionne une caméra inexistante ou non autorisée.",
        "ar": "يشير السؤال إلى كاميرا غير موجودة أو غير مسموح لك بالوصول إليها.",
    },
    QueryErrorCode.NO_AUTHORIZED_SCOPE: {
        "en": "You have no authorized cameras to search.",
        "fr": "Vous n'avez aucune caméra autorisée à interroger.",
        "ar": "لا توجد كاميرات مسموح لك بالبحث فيها.",
    },
    QueryErrorCode.INVALID_PLAN: {
        "en": "I could not interpret the question. Please rephrase it.",
        "fr": "Je n'ai pas pu interpréter la question. Merci de la reformuler.",
        "ar": "لم أتمكن من فهم السؤال. يرجى إعادة صياغته.",
    },
}
FRENCH_WORDS = {
    "quand", "combien", "est", "une", "des", "les", "le", "la", "du", "qui", "que", "quelqu",
    "entre", "apres", "avant", "aujourd", "hier", "matin", "soir", "dans", "avec", "sur",
    "pres", "personne", "personnes", "voiture", "voitures", "trouve", "montre", "resume",
    "homme", "femme", "femmes", "sac", "il", "elle", "ce", "cette", "ces", "au", "aux",
}  # fmt: skip
FRENCH_LETTERS = re.compile(r"[àâçéèêëîïôûùüÿœ]", re.IGNORECASE)


class LLMClient(Protocol):
    def complete_json(self, *, system: str, user: str, json_schema: dict) -> str:
        """Return one JSON object constrained by json_schema."""


@dataclass(frozen=True)
class CameraInfo:
    name: str
    timezone: str


@dataclass(frozen=True)
class PlanningContext:
    now: datetime  # timezone-aware time of the request
    default_timezone: str
    cameras: dict[UUID, CameraInfo] = field(default_factory=dict)  # authorized cameras only
    period: QueryTimeRange | None = None  # chosen in the interface; used when no time is asked
    previous_plan: QueryPlan | None = None  # last plan of this conversation, for follow-ups


class PlanDraft(Contract):
    """What the LLM is asked to produce. Time stays as copied text."""

    question_type: QuestionType
    camera_ids: list[UUID] = Field(default_factory=list)
    time_expression: NonEmptyStr | None = None
    subjects: list[SubjectFilter] = Field(default_factory=list)
    event_types: list[EventType] = Field(default_factory=list)
    actions: list[NonEmptyStr] = Field(default_factory=list)
    aggregation: Aggregation = Aggregation.NONE
    search_text: NonEmptyStr | None = None
    follows_previous: bool = False  # "and this afternoon?", "what about the parking camera?"


class PlanError(ValueError):
    def __init__(self, code: QueryErrorCode, detail: str = "") -> None:
        super().__init__(detail or code.value)
        self.code = code


# A bag named without its kind ("un sac", "a bag", Tunisian "ساك") may be any carried class.
GENERIC_BAG = re.compile(r"\b(sacs?|sacoches?|bags?)\b|(?<![\u0621-\u064a])ساك(?![\u0621-\u064a])")
SPECIFIC_BAG = re.compile(
    r"\bsacs? a (dos|main)\b|\b(valises?|cartables?|backpacks?|rucksacks?|handbags?|purses?"
    r"|suitcases?|luggage|school ?bags?|hand ?bags?|back ?packs?)\b"
)


# Every word for something a P08 carried object can be: backpack, handbag or suitcase.
BAG_WORD = re.compile(
    r"\b(?:sacs?|sacoches?|valises?|cartables?|bagages?|bags?|backpacks?|rucksacks?|handbags?"
    r"|purses?|suitcases?|luggage|baggage|totes?|chanta|shanta|back ?packs?|hand ?bags?)\b"
    r"|(?<![\u0621-\u064a])(?:[وفبلك]|ال|[وفبلك]ال|لل)?"  # attached prefixes: بساك، والشنطة
    r"(?:ساك(?![\u0621-\u064a])|(?:شنط|حقيب|حقائب|فاليز|كرطاب)[\u0621-\u064a]*)"  # حقيبتها
)


def named_carried(question: str, subjects: list[SubjectFilter]) -> list[SubjectFilter]:
    """Keep carried objects only when the question names a bag or a suitcase.

    The model maps other things in a hand to the nearest carried class ("a handheld device"
    became a handbag in the HallWide pilot), which then filters out the right person.
    """
    if BAG_WORD.search(normalize(question)):
        return subjects
    return [s.model_copy(update={"carried": []}) if s.carried else s for s in subjects]


def any_bag(question: str, subjects: list[SubjectFilter]) -> list[SubjectFilter]:
    """A generic bag means backpack OR handbag OR suitcase: one subject per class.

    The model picks one class for "un sac" (usually backpack), which would miss people with a
    handbag or a suitcase. Only a person subject with a single carried object is widened, and
    only when the question names no specific bag. Arabic "حقيبة" alone stays as planned
    (handbag in the annotated cases).
    """
    normalized = normalize(question)
    if not GENERIC_BAG.search(normalized) or SPECIFIC_BAG.search(normalized):
        return subjects
    widened: list[SubjectFilter] = []
    for subject in subjects:
        if subject.object_class != ObjectClass.PERSON or len(subject.carried) != 1:
            widened.append(subject)
            continue
        carried = subject.carried[0]
        for cls in CARRIED_CLASSES:
            item = carried.model_copy(update={"object_class": cls})
            widened.append(subject.model_copy(update={"carried": [item]}))
    unique: list[SubjectFilter] = []
    for subject in widened:
        if subject not in unique:
            unique.append(subject)
    return unique


@cache
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _inherit(draft: PlanDraft, previous: QueryPlan, context: PlanningContext) -> PlanDraft:
    """A follow-up keeps what it does not change: cameras, the searched subject, and what
    the subject does. "And the person with the blue suitcase?" after "when did a person with
    a red backpack enter?" changes the subject and keeps the entry."""
    changes: dict = {}
    if not draft.camera_ids:
        changes["camera_ids"] = [c for c in previous.camera_ids if c in context.cameras]
    if not draft.subjects:
        changes["subjects"] = previous.subjects
    if not (draft.event_types or draft.actions):
        changes |= {"event_types": previous.event_types, "actions": previous.actions}
    if not (draft.subjects or draft.event_types or draft.actions) and draft.search_text is None:
        changes["search_text"] = previous.search_text
    return draft.model_copy(update=changes)


def detect_language(question: str) -> str:
    if re.search(r"[\u0600-\u06ff]", question):
        return "ar"
    if FRENCH_LETTERS.search(question):
        return "fr"
    words = set(re.findall(r"[a-z]+", normalize(question)))
    return "fr" if words & FRENCH_WORDS else "en"


class QueryPlanner:
    def __init__(self, llm: LLMClient, *, max_attempts: int = 2) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.llm = llm
        self.max_attempts = max_attempts

    def plan(self, question: str, context: PlanningContext) -> QueryPlan | QueryRejection:
        language = detect_language(question)
        if find_sensitive(question):
            return self._sensitive(question, language)
        feedback = ""
        for _ in range(self.max_attempts):
            raw = self.llm.complete_json(
                system=system_prompt(),
                user=self._user_message(question, context, feedback),
                json_schema=PlanDraft.model_json_schema(by_alias=True),
            )
            try:
                plan = self._build(question, language, raw, context)
            except PlanError as error:
                if error.code == QueryErrorCode.INVALID_PLAN:
                    feedback = str(error)
                    continue
                return self._reject(question, language, error.code)
            except (ValidationError, ValueError) as error:
                feedback = str(error)[:1000]
                continue
            if find_sensitive(" ".join([plan.search_text or "", *plan.actions])):
                return self._sensitive(question, language)
            return plan
        return self._reject(question, language, QueryErrorCode.INVALID_PLAN, retryable=True)

    def _build(self, question: str, language: str, raw: str, context: PlanningContext):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as error:
            raise PlanError(QueryErrorCode.INVALID_PLAN, f"Output is not JSON: {error}") from error
        draft = PlanDraft.model_validate(data)
        # Before inheritance: a follow-up keeps the bag its previous question named.
        draft = draft.model_copy(update={"subjects": named_carried(question, draft.subjects)})
        previous = context.previous_plan if draft.follows_previous else None
        unknown = [c for c in draft.camera_ids if c not in context.cameras]
        if unknown:
            raise PlanError(QueryErrorCode.UNKNOWN_CAMERA)
        if previous is not None:
            draft = _inherit(draft, previous, context)
        # Every authorized camera is the same scope as none named ("on all cameras").
        # Q5 keeps its cameras: they say where to follow from and to.
        if (
            draft.question_type != QuestionType.CROSS_CAMERA
            and len(context.cameras) > 1
            and set(draft.camera_ids) == set(context.cameras)
        ):
            draft = draft.model_copy(update={"camera_ids": []})

        # Preserve an explicit day even when the structure-only model omits it.
        # Dates still come from the request clock and camera timezone, never the model.
        normalized = normalize(question)
        today = re.search(TODAY, normalized)
        if draft.time_expression is None and today:
            other_day = re.search(YESTERDAY, normalized) or re.search(BEFORE_YESTERDAY, normalized)
            # "the car from yesterday came back today": keep only "today", not the first day named.
            expression = today.group(0) if other_day else question
            draft = draft.model_copy(update={"time_expression": expression})

        time_range = previous.time_range if previous and previous.time_range else context.period
        if draft.time_expression:
            zones = {context.cameras[c].timezone for c in (draft.camera_ids or context.cameras)}
            zone = zones.pop() if len(zones) == 1 else context.default_timezone
            reference = None
            if previous is not None and previous.time_range is not None:
                reference = previous.time_range.t_start_abs.astimezone(ZoneInfo(zone)).date()
            time_range = resolve_time_expression(
                draft.time_expression,
                TimeContext(now=context.now, timezone=zone, reference_day=reference),
            )
            if time_range is None and WHOLE_RECORDING.search(normalize(draft.time_expression)):
                # "pendant l'enregistrement": the period chosen in the interface, else all of it.
                time_range = context.period
                if time_range is None and draft.question_type == QuestionType.RANGE_SUMMARY:
                    raise PlanError(QueryErrorCode.UNRESOLVED_TIME)
            elif time_range is None:
                raise PlanError(QueryErrorCode.UNRESOLVED_TIME)

        return QueryPlan(
            producer_version=PRODUCER_VERSION,
            question=question,
            language=language,
            question_type=draft.question_type,
            camera_ids=draft.camera_ids,
            time_range=time_range,
            subjects=any_bag(question, draft.subjects),
            event_types=draft.event_types,
            actions=draft.actions,
            aggregation=draft.aggregation,
            search_text=draft.search_text,
        )

    @staticmethod
    def _user_message(question: str, context: PlanningContext, feedback: str) -> str:
        cameras = [{"id": str(cid), "name": info.name} for cid, info in context.cameras.items()]
        message = {"question": question, "available_cameras": cameras}
        if context.previous_plan is not None:
            previous = context.previous_plan
            message["previous_question"] = previous.question
            message["previous_plan"] = previous.model_dump(
                mode="json",
                by_alias=True,
                exclude_none=True,
                include={"question_type", "camera_ids", "subjects", "event_types", "actions"},
            ) | {"time": previous.time_range.expression if previous.time_range else None}
        if feedback:
            message["previous_output_error"] = feedback
        return json.dumps(message, ensure_ascii=False)

    @staticmethod
    def _sensitive(question: str, language: str) -> QueryRejection:
        return QueryRejection(
            producer_version=PRODUCER_VERSION,
            question=question,
            language=language,
            code=QueryErrorCode.SENSITIVE_ATTRIBUTE,
            message=REJECTION_MESSAGES[language],
        )

    @staticmethod
    def _reject(
        question: str, language: str, code: QueryErrorCode, *, retryable: bool = False
    ) -> QueryRejection:
        return QueryRejection(
            producer_version=PRODUCER_VERSION,
            question=question,
            language=language,
            code=code,
            message=MESSAGES[code][language],
            retryable=retryable or code == QueryErrorCode.UNRESOLVED_TIME,
        )
