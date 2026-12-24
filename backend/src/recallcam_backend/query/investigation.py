"""R12 online question workflow: plan -> retrieve -> read -> checked answer, with progress.

It connects R02, R04, R05, R08, R09 and R11. The runtime injects real persistence and
configured HTTP services. An empty archive still reaches the answering agent; tools
explain unavailable indexed data and never turn missing coverage into a zero count.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from recallcam_backend.query.agent import AnswerAgent, Cancelled, EventSink
from recallcam_backend.query.authorization import (
    AccessDenied,
    Caller,
    Catalogue,
    build_scope,
    check_caller,
)
from recallcam_backend.query.planner import CameraInfo, PlanningContext, QueryPlanner
from recallcam_backend.query.ranking import Ranker, RankingUnavailable, route
from recallcam_backend.query.tools import (
    CaptionStore,
    ClipInspector,
    Grounder,
    SummaryStore,
    Toolkit,
    TrackStore,
)
from recallcam_shared.contracts.answer import Answer
from recallcam_shared.contracts.query import (
    QueryErrorCode,
    QueryPlan,
    QueryRejection,
    QueryTimeRange,
)
from recallcam_shared.contracts.stream import Step

PRODUCER_VERSION = "r12-investigation/0.1"
MAX_QUESTION_CHARS = 1000

_OUTSIDE_PERIOD = {
    "en": "The time in your question is outside the selected period. Change one of them.",
    "fr": "L'heure de votre question est en dehors de la période choisie. Modifiez l'une ou "
    "l'autre.",
    "ar": "الوقت المذكور في سؤالك خارج الفترة المحددة. يرجى تغيير أحدهما.",
}
_NOT_INDEXED = {
    "en": "No indexed recording covers these cameras yet. This does not mean that nothing "
    "happened.",
    "fr": "Aucun enregistrement indexé ne couvre encore ces caméras. Cela ne signifie pas qu'il "
    "ne s'est rien passé.",
    "ar": "لا يوجد بعد تسجيل مفهرس لهذه الكاميرات. هذا لا يعني أنه لم يحدث شيء.",
}
_NO_CAMERA = {
    "en": "One of the selected cameras is not available to you.",
    "fr": "Une des caméras choisies ne vous est pas accessible.",
    "ar": "إحدى الكاميرات المحددة غير متاحة لك.",
}
_REASONS = {
    QueryErrorCode.INDEX_UNAVAILABLE: _NOT_INDEXED,
    QueryErrorCode.UNKNOWN_CAMERA: _NO_CAMERA,
    QueryErrorCode.NO_AUTHORIZED_SCOPE: _NO_CAMERA,
}


class InvestigationRequest(BaseModel):
    """A question, with optional limits chosen in the interface."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    purpose: str = Field(min_length=3, max_length=300)  # why this search is needed (P5)
    camera_ids: list[UUID] = Field(default_factory=list, max_length=100)  # empty: all
    t_start_abs: AwareDatetime | None = None
    t_end_abs: AwareDatetime | None = None

    @field_validator("question", "purpose", mode="before")
    @classmethod
    def trimmed(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def complete_period(self) -> Self:
        if (self.t_start_abs is None) != (self.t_end_abs is None):
            raise ValueError("Give both ends of the period, or neither.")
        if self.t_start_abs and self.t_end_abs <= self.t_start_abs:
            raise ValueError("The period end must be later than its start.")
        return self


@dataclass
class Investigator:
    """Shared by all questions; each call builds its own toolkit for one caller."""

    planner: QueryPlanner
    agent: AnswerAgent
    ranker: Ranker
    catalogue: Callable[[], Catalogue]  # published revisions, read at each call (P15)
    cameras: Callable[[], Mapping[UUID, CameraInfo]]
    default_timezone: str
    captions: CaptionStore | None = None
    tracks: TrackStore | None = None
    summaries: SummaryStore | None = None
    grounder: Grounder | None = None
    inspector: ClipInspector | None = None
    inspector_factory: Callable[[Caller, QueryPlan], ClipInspector] | None = None
    grounder_factory: Callable[[Caller, QueryPlan], Grounder] | None = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    def run(
        self,
        request: InvestigationRequest,
        caller: Caller,
        progress: Callable[..., None] = lambda step, language=None: None,
        query_id: UUID | None = None,
        events: EventSink = lambda kind, fields: None,
        cancel: threading.Event | None = None,
    ) -> Answer | QueryRejection:
        """LLMError from the planner reaches the caller; the agent turns its own into a status.

        `events` receives tool cards and checked answer text. Setting `cancel` stops the
        work: `agent.Cancelled` is raised before any further tool or model call.
        """
        check_caller(caller)
        progress(Step.PLANNING)
        known = self.cameras()
        # The planner only sees the chosen cameras, so it cannot pick another one.
        chosen = {cid: known[cid] for cid in request.camera_ids if cid in known}
        period = self._period(request, chosen or known)
        plan = self.planner.plan(
            request.question,
            PlanningContext(
                now=self._reference(period),
                default_timezone=self.default_timezone,
                cameras=dict(chosen if request.camera_ids else known),
                period=period,
            ),
        )
        if isinstance(plan, QueryRejection):
            return plan
        if len(chosen) != len(set(request.camera_ids)):
            return _reject(plan, QueryErrorCode.UNKNOWN_CAMERA, _NO_CAMERA)
        if request.camera_ids and not plan.camera_ids:
            plan = plan.model_copy(update={"camera_ids": list(chosen)})
        if period is not None:
            limited = _intersect(plan.time_range, period)
            if limited is None:
                return _reject(plan, QueryErrorCode.UNRESOLVED_TIME, _OUTSIDE_PERIOD)
            plan = plan.model_copy(update={"time_range": limited})

        if cancel is not None and cancel.is_set():
            raise Cancelled([])
        progress(Step.SEARCHING, plan.language)  # the page translates tool cards with it
        query_id = query_id or uuid4()
        toolkit = Toolkit(
            query_id=query_id,
            plan=plan,
            caller=caller,
            catalogue=self.catalogue,
            ranker=self.ranker,
            default_timezone=self.default_timezone,
            captions=self.captions,
            tracks=self.tracks,
            summaries=self.summaries,
            grounder=(
                self.grounder_factory(caller, plan) if self.grounder_factory else self.grounder
            ),
            inspector=(
                self.inspector_factory(caller, plan) if self.inspector_factory else self.inspector
            ),
        )
        try:
            catalogue = self.catalogue()
            scope = build_scope(caller, plan, catalogue)
            report = self.ranker.rank(query_id, plan, scope, catalogue)
            if all(retriever in report.skipped for retriever in route(plan)):
                ranked, captions = None, {}
            else:
                ranked = report.results
                captions = toolkit.seed(ranked)
            # A summary question usually has no search text, so every retriever is skipped:
            # the stored summaries of the period are then its only first evidence.
            overview = toolkit.overview()
            scene = toolkit.scene()
        except AccessDenied as error:
            if error.code != QueryErrorCode.INDEX_UNAVAILABLE:
                return _reject(plan, error.code, _REASONS.get(error.code, _NOT_INDEXED))
            ranked, captions, overview, scene = None, {}, None, None
        except RankingUnavailable:
            ranked, captions, overview, scene = None, {}, None, None

        return self.agent.answer(
            query_id,
            plan,
            toolkit.tools(),
            ranked,
            captions,
            overview=overview,
            scene=scene,
            cameras={cid: info.name for cid, info in known.items()},
            timezone=self.default_timezone,
            progress=lambda step: progress(Step(step.value)),
            events=events,
            cancel=cancel,
        )

    def _period(
        self, request: InvestigationRequest, cameras: Mapping[UUID, CameraInfo]
    ) -> QueryTimeRange | None:
        if request.t_start_abs is None:
            return None
        zones = {camera.timezone for camera in cameras.values()}
        name = zones.pop() if len(zones) == 1 else self.default_timezone
        zone = ZoneInfo(name)
        return QueryTimeRange(
            t_start_abs=request.t_start_abs.astimezone(zone),
            t_end_abs=request.t_end_abs.astimezone(zone),
            timezone=name,
        )

    def _reference(self, period: QueryTimeRange | None) -> datetime:
        """With 12 December selected, "between 14:00 and 16:00" means that day, not today."""
        now = self.now()
        if period is None:
            return now
        return min(now, period.t_end_abs - timedelta(microseconds=1))


def _intersect(asked: QueryTimeRange | None, period: QueryTimeRange) -> QueryTimeRange | None:
    if asked is None:
        return period
    start = max(asked.t_start_abs, period.t_start_abs)
    end = min(asked.t_end_abs, period.t_end_abs)
    if end <= start:
        return None
    return asked.model_copy(update={"t_start_abs": start, "t_end_abs": end})


def _reject(plan: QueryPlan, code: QueryErrorCode, messages: Mapping[str, str]) -> QueryRejection:
    return QueryRejection(
        producer_version=PRODUCER_VERSION,
        question=plan.question,
        language=plan.language,
        code=code,
        message=messages[plan.language],
        retryable=code in (QueryErrorCode.INDEX_UNAVAILABLE, QueryErrorCode.UNRESOLVED_TIME),
    )
