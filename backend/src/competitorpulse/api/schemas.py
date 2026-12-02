"""Request and response bodies, camelCase in JSON. The frontend is generated from this schema."""

from datetime import UTC, date, datetime
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from competitorpulse.types import (
    ChangeKind,
    FieldName,
    Outcome,
    SummaryReason,
    SummarySource,
    SummaryStatus,
)

# Case is kept: source ids are case-sensitive.
COMPETITOR_ID_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
FAILING_AFTER: Final = 3

CompetitorStatus = Literal["pending", "active", "failing", "delisted", "not_found"]


def _to_utc(value: datetime) -> datetime:
    # The session time zone decides the offset psycopg returns; the API always answers in UTC.
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_to_utc)]


def competitor_status(
    listed: bool | None, has_listing: bool, consecutive_failures: int
) -> CompetitorStatus:
    # A 404 stands until the source answers again: a failed poll is not an answer.
    if listed is False:
        return "delisted" if has_listing else "not_found"
    if consecutive_failures >= FAILING_AFTER:
        return "failing"
    return "active" if listed else "pending"


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, serialize_by_alias=True
    )


class CompetitorIn(ApiModel):
    id: Annotated[
        str,
        StringConstraints(strict=True, strip_whitespace=True, pattern=COMPETITOR_ID_PATTERN),
    ]


class CompetitorOut(ApiModel):
    id: str
    created_at: UtcDatetime
    status: CompetitorStatus
    last_polled_at: UtcDatetime | None
    last_changed_at: UtcDatetime | None
    changed_last_24h: bool = Field(alias="changedLast24h")


class FieldChangeOut(ApiModel):
    field: FieldName
    from_: str = Field(alias="from")
    to: str


class SnapshotOut(ApiModel):
    id: int
    fetched_at: UtcDatetime
    outcome: Outcome
    detail: str | None
    # The four listing fields are null unless outcome is "ok": a failed poll obtained no listing.
    title: str | None
    tagline: str | None
    price: str | None
    description: str | None
    changed: bool
    change_kind: ChangeKind | None
    changed_fields: list[FieldChangeOut] | None
    summary: str | None
    summary_status: SummaryStatus
    summary_source: SummarySource | None
    summary_reason: SummaryReason | None
    summary_detail: str | None
    summary_attempts: int


class LlmBudgetOut(ApiModel):
    day: date
    used: int
    cap: int


class StatusOut(ApiModel):
    poll_interval_seconds: float
    tracked: int
    overdue: int
    oldest_overdue_seconds: float | None
    llm: LlmBudgetOut


class HealthOut(ApiModel):
    status: Literal["ok"]


class ErrorOut(ApiModel):
    detail: str
