"""R14 application data and camera-local eligibility; P01/R01 remain unchanged."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.query import SubjectFilter

CHANNEL_PREFIX = "recallcam:notifications:"


class RuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=3, max_length=300)
    description: str = Field(default="", max_length=1000)
    kind: Literal["event", "semantic"] = "event"
    camera_id: UUID
    enabled: bool = True
    email_enabled: bool = False
    include_historical: bool = False
    event_type: EventType | None = None
    subject: SubjectFilter | None = None
    line_id: UUID | None = None
    zone_id: UUID | None = None
    min_duration_seconds: float = Field(default=0, ge=0, le=86400)
    min_confidence: float = Field(default=0.65, ge=0, le=1)
    daily_start: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    daily_end: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    date_start: date | None = None
    date_end: date | None = None

    @model_validator(mode="after")
    def consistent(self):
        if len(set(self.weekdays)) != len(self.weekdays) or any(
            d not in range(7) for d in self.weekdays
        ):
            raise ValueError("Choose distinct weekdays from Monday (0) to Sunday (6).")
        if bool(self.daily_start) != bool(self.daily_end) or (
            self.daily_start and self.daily_start == self.daily_end
        ):
            raise ValueError("Choose both daily times with different start and end, or neither.")
        if self.date_start and self.date_end and self.date_start > self.date_end:
            raise ValueError("The end date must not precede the start date.")
        if self.kind == "event":
            if self.description:
                raise ValueError("Use a description rule for natural-language conditions.")
            if self.event_type is None:
                raise ValueError("Choose an event type.")
            if self.min_duration_seconds and self.event_type not in (
                EventType.STOP,
                EventType.DWELL,
                EventType.LOITERING,
            ):
                raise ValueError("A duration condition needs STOP, DWELL or LOITERING.")
        elif not self.description or any(
            (self.event_type, self.subject, self.line_id, self.zone_id, self.min_duration_seconds)
        ):
            raise ValueError(
                "Description rules need a description; event filters belong to event rules."
            )
        return self


class RuleUpdate(RuleInput):
    expected_version: int = Field(ge=1)


class RuleToggle(BaseModel):
    enabled: bool
    expected_version: int = Field(ge=1)


def eligible_windows(rule, configuration: RuleInput, start: datetime, end: datetime):
    """UTC recording intersections. Overnight schedules belong to their starting day."""
    if not configuration.include_historical:
        start = max(start, rule.created_at)
    if start >= end:
        return []
    zone = ZoneInfo(rule.timezone)
    day = start.astimezone(zone).date() - timedelta(days=1)
    last = end.astimezone(zone).date()
    # Recordings are bounded; reject impossible metadata rather than allocate an unbounded list.
    if (last - day).days > 366:
        raise ValueError("The recording is too long for standing-query evaluation.")
    windows = []
    while day <= last:
        if (
            day.weekday() in configuration.weekdays
            and (not configuration.date_start or day >= configuration.date_start)
            and (not configuration.date_end or day <= configuration.date_end)
        ):
            begin = datetime.combine(
                day, time.fromisoformat(configuration.daily_start or "00:00"), zone
            )
            if configuration.daily_end:
                finish_day = day + timedelta(
                    days=configuration.daily_end < configuration.daily_start
                )
                finish = datetime.combine(
                    finish_day, time.fromisoformat(configuration.daily_end), zone
                )
            else:
                finish = datetime.combine(day + timedelta(days=1), time(), zone)
            a, b = max(start, begin.astimezone(UTC)), min(end, finish.astimezone(UTC))
            if a < b:
                windows.append((a, b))
        day += timedelta(days=1)
    return windows
