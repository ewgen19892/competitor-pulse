"""Endpoints. They only read and write PostgreSQL; polling and summaries belong to the worker."""

import re
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import Date, Row, cast, false, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.api.schemas import (
    COMPETITOR_ID_PATTERN,
    CompetitorIn,
    CompetitorOut,
    ErrorOut,
    FieldChangeOut,
    HealthOut,
    LlmBudgetOut,
    SnapshotOut,
    StatusOut,
    competitor_status,
)
from competitorpulse.config import Settings
from competitorpulse.db.models import Competitor, ListingVersion, Snapshot
from competitorpulse.summaries.budget import llm_calls_on
from competitorpulse.types import FRONT_OF_QUEUE

# 90 days at the production interval is about 8,600 polls, so the default is the whole history.
MAX_SNAPSHOTS: Final = 10_000
# Snapshot ids are bigint; a larger cursor would be a database error instead of a 422.
MAX_SNAPSHOT_ID: Final = 2**63 - 1
_COMPETITOR_ID: Final = re.compile(COMPETITOR_ID_PATTERN)

router = APIRouter(prefix="/api")


async def _session(request: Request) -> AsyncIterator[AsyncSession]:
    sessions: async_sessionmaker[AsyncSession] = request.app.state.sessions
    async with sessions() as session:
        yield session


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _tracked_id(id: str) -> str:
    """The path id, or 404 before any query: an id the pattern rejects can never be tracked.

    It also keeps values the database refuses, such as a NUL byte, away from it.
    """
    if _COMPETITOR_ID.fullmatch(id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{id!r} is not tracked")
    return id


SessionDep = Annotated[AsyncSession, Depends(_session)]
SettingsDep = Annotated[Settings, Depends(_settings)]
PathIdDep = Annotated[str, Depends(_tracked_id)]


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorOut, "description": description}


_COMPETITOR_COLUMNS = (
    Competitor.id,
    Competitor.created_at,
    Competitor.listed,
    Competitor.current_version_id.is_not(None).label("has_listing"),
    Competitor.consecutive_failures,
    Competitor.last_polled_at,
    Competitor.last_changed_at,
    # By the database clock, like every other timestamp the row holds.
    func.coalesce(Competitor.last_changed_at >= func.now() - timedelta(hours=24), false()).label(
        "changed_last_24h"
    ),
)


def _competitor_out(row: Row[*tuple[Any, ...]]) -> CompetitorOut:
    return CompetitorOut(
        id=row.id,
        created_at=row.created_at,
        status=competitor_status(row.listed, row.has_listing, row.consecutive_failures),
        last_polled_at=row.last_polled_at,
        last_changed_at=row.last_changed_at,
        changed_last_24h=row.changed_last_24h,
    )


@router.get("/competitors", operation_id="listCompetitors")
async def list_competitors(session: SessionDep) -> list[CompetitorOut]:
    rows = await session.execute(
        select(*_COMPETITOR_COLUMNS)
        .where(Competitor.removed_at.is_(None))
        .order_by(Competitor.created_at, Competitor.id)
    )
    return [_competitor_out(row) for row in rows]


@router.post(
    "/competitors",
    operation_id="addCompetitor",
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_409_CONFLICT: _error("The competitor is already tracked.")},
)
async def add_competitor(body: CompetitorIn, session: SessionDep) -> CompetitorOut:
    """Track a competitor, or restore a removed one with its history; it is polled next."""
    # No unique violation to catch: the insert skips an existing row and the restore matches only
    # a removed one, so of two simultaneous requests exactly one succeeds.
    async with session.begin():
        row = (
            await session.execute(
                insert(Competitor)
                .values(id=body.id, next_poll_at=FRONT_OF_QUEUE)
                .on_conflict_do_nothing(index_elements=[Competitor.id])
                .returning(*_COMPETITOR_COLUMNS)
            )
        ).one_or_none()
        if row is None:
            row = (
                await session.execute(
                    update(Competitor)
                    .where(Competitor.id == body.id, Competitor.removed_at.is_not(None))
                    .values(removed_at=None, next_poll_at=FRONT_OF_QUEUE)
                    .returning(*_COMPETITOR_COLUMNS)
                )
            ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{body.id} is already tracked")
    return _competitor_out(row)


@router.delete(
    "/competitors/{id}",
    operation_id="removeCompetitor",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={status.HTTP_404_NOT_FOUND: _error("The competitor is not tracked.")},
)
async def remove_competitor(id: PathIdDep, session: SessionDep) -> None:
    """Hide the competitor and stop polling it; its history stays for a later restore."""
    async with session.begin():
        removed = (
            await session.execute(
                update(Competitor)
                .where(Competitor.id == id, Competitor.removed_at.is_(None))
                .values(removed_at=func.now())
                .returning(Competitor.id)
            )
        ).one_or_none()
    if removed is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{id} is not tracked")


@router.get(
    "/competitors/{id}/snapshots",
    operation_id="listSnapshots",
    responses={status.HTTP_404_NOT_FOUND: _error("The competitor is not tracked.")},
)
async def list_snapshots(
    id: PathIdDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MAX_SNAPSHOTS)] = MAX_SNAPSHOTS,
    before: Annotated[
        int | None, Query(gt=0, le=MAX_SNAPSHOT_ID, description="Id of the last snapshot received.")
    ] = None,
) -> list[SnapshotOut]:
    tracked = await session.scalar(
        select(Competitor.id).where(Competitor.id == id, Competitor.removed_at.is_(None))
    )
    if tracked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{id} is not tracked")
    query = (
        select(
            Snapshot,
            ListingVersion.title,
            ListingVersion.tagline,
            ListingVersion.price_display,
            ListingVersion.description,
        )
        .outerjoin(
            ListingVersion,
            (ListingVersion.id == Snapshot.version_id) & (Snapshot.outcome == "ok"),
        )
        .where(Snapshot.competitor_id == id)
        .order_by(Snapshot.id.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(Snapshot.id < before)
    rows = await session.execute(query)
    return [
        SnapshotOut(
            id=snapshot.id,
            fetched_at=snapshot.fetched_at,
            outcome=snapshot.outcome,
            detail=snapshot.detail,
            title=title,
            tagline=tagline,
            price=price,
            description=description,
            changed=snapshot.changed,
            change_kind=snapshot.change_kind,
            changed_fields=(
                None
                if snapshot.changed_fields is None
                else [FieldChangeOut.model_validate(change) for change in snapshot.changed_fields]
            ),
            summary=snapshot.summary,
            summary_status=snapshot.summary_status,
            summary_source=snapshot.summary_source,
            summary_reason=snapshot.summary_reason,
            summary_detail=snapshot.summary_detail,
            summary_attempts=snapshot.summary_attempts,
        )
        for snapshot, title, tagline, price, description in rows
    ]


@router.get("/status", operation_id="getStatus")
async def get_status(session: SessionDep, settings: SettingsDep) -> StatusOut:
    overdue = Competitor.next_poll_at <= func.now()
    figures = (
        await session.execute(
            select(
                cast(func.timezone("UTC", func.now()), Date).label("day"),
                func.count().label("tracked"),
                func.count().filter(overdue).label("overdue"),
                # Never-polled competitors sit at a fixed date far in the past; they are not lag.
                func.extract(
                    "epoch",
                    func.now()
                    - func.min(Competitor.next_poll_at).filter(
                        overdue, Competitor.next_poll_at != FRONT_OF_QUEUE
                    ),
                ).label("oldest_overdue_seconds"),
            ).where(Competitor.removed_at.is_(None))
        )
    ).one()
    oldest = figures.oldest_overdue_seconds
    return StatusOut(
        poll_interval_seconds=settings.poll_interval_seconds,
        tracked=figures.tracked,
        overdue=figures.overdue,
        oldest_overdue_seconds=None if oldest is None else float(oldest),
        llm=LlmBudgetOut(
            day=figures.day,
            used=await llm_calls_on(session, figures.day),
            cap=settings.llm_daily_call_cap,
        ),
    )


@router.get(
    "/health",
    operation_id="getHealth",
    response_model=HealthOut,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: _error("The database does not answer.")},
)
async def get_health(session: SessionDep) -> HealthOut | JSONResponse:
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError, OSError:
        return JSONResponse({"detail": "database unavailable"}, status.HTTP_503_SERVICE_UNAVAILABLE)
    return HealthOut(status="ok")
