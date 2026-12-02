"""The schedule lives in `competitors.next_poll_at`; these move a competitor through it."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor


@dataclass(frozen=True, slots=True)
class Claim:
    competitor_id: str
    previous_due: datetime


async def claim_next_due(
    sessions: async_sessionmaker[AsyncSession], interval_seconds: float
) -> Claim | None:
    """Take the most overdue tracked competitor and schedule its next poll, in one statement.

    SKIP LOCKED lets a concurrent claimer pass over a row being claimed instead of waiting for it.
    The next poll is set now, so a crash mid-poll leaves nothing to clean up.
    """
    due = (
        select(Competitor.id, Competitor.next_poll_at)
        .where(Competitor.removed_at.is_(None), Competitor.next_poll_at <= func.now())
        .order_by(Competitor.next_poll_at, Competitor.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .cte("due")
    )
    statement = (
        update(Competitor)
        .where(Competitor.id == due.c.id)
        .values(next_poll_at=func.now() + timedelta(seconds=interval_seconds))
        .returning(Competitor.id, due.c.next_poll_at)
    )
    async with sessions.begin() as session:
        result = await session.execute(statement, execution_options={"synchronize_session": False})
        row = result.one_or_none()
    return None if row is None else Claim(row[0], row[1])


async def restore_due(sessions: async_sessionmaker[AsyncSession], claim: Claim) -> None:
    """Give a claimed competitor its previous due time back, so it is the next to be claimed.

    `least` keeps an earlier time, such as the front-of-queue time of a competitor that was
    removed and re-added while its poll was in flight.
    """
    async with sessions.begin() as session:
        await session.execute(
            update(Competitor)
            .where(Competitor.id == claim.competitor_id)
            .values(next_poll_at=func.least(Competitor.next_poll_at, claim.previous_due)),
            execution_options={"synchronize_session": False},
        )
