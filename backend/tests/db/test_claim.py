from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor
from competitorpulse.polling.claim import claim_next_due, restore_due
from competitorpulse.types import FRONT_OF_QUEUE

INTERVAL = 900.0


async def add(
    sessions: async_sessionmaker[AsyncSession],
    competitor_id: str,
    next_poll_at: datetime,
    *,
    removed: bool = False,
) -> None:
    async with sessions.begin() as session:
        session.add(
            Competitor(
                id=competitor_id,
                next_poll_at=next_poll_at,
                removed_at=datetime.now(UTC) if removed else None,
            )
        )


async def db_now(sessions: async_sessionmaker[AsyncSession]) -> datetime:
    async with sessions() as session:
        now = await session.scalar(select(func.now()))
    assert now is not None
    return now


async def next_poll_at(sessions: async_sessionmaker[AsyncSession], competitor_id: str) -> datetime:
    async with sessions() as session:
        value = await session.scalar(
            select(Competitor.next_poll_at).where(Competitor.id == competitor_id)
        )
    assert value is not None
    return value


async def test_nothing_due_returns_none(sessions: async_sessionmaker[AsyncSession]) -> None:
    assert await claim_next_due(sessions, INTERVAL) is None
    await add(sessions, "later", await db_now(sessions) + timedelta(minutes=5))
    assert await claim_next_due(sessions, INTERVAL) is None


async def test_most_overdue_is_claimed_first(sessions: async_sessionmaker[AsyncSession]) -> None:
    now = await db_now(sessions)
    await add(sessions, "b", now - timedelta(minutes=1))
    await add(sessions, "a", now - timedelta(minutes=10))

    first = await claim_next_due(sessions, INTERVAL)
    second = await claim_next_due(sessions, INTERVAL)

    assert first is not None and first.competitor_id == "a"
    assert second is not None and second.competitor_id == "b"
    assert await claim_next_due(sessions, INTERVAL) is None


async def test_claim_schedules_the_next_poll_and_returns_the_old_due_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    due = await db_now(sessions) - timedelta(minutes=3)
    await add(sessions, "a", due)

    claim = await claim_next_due(sessions, INTERVAL)
    expected = await db_now(sessions) + timedelta(seconds=INTERVAL)

    assert claim is not None
    assert claim.competitor_id == "a"
    assert claim.previous_due == due
    assert abs(await next_poll_at(sessions, "a") - expected) < timedelta(seconds=1)


async def test_removed_competitor_is_never_claimed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions, "gone", FRONT_OF_QUEUE, removed=True)

    assert await claim_next_due(sessions, INTERVAL) is None
    assert await next_poll_at(sessions, "gone") == FRONT_OF_QUEUE


async def test_new_competitor_jumps_a_backlog(sessions: async_sessionmaker[AsyncSession]) -> None:
    now = await db_now(sessions)
    for minutes in range(1, 6):
        await add(sessions, f"old-{minutes}", now - timedelta(minutes=minutes))
    await add(sessions, "new", FRONT_OF_QUEUE)

    claim = await claim_next_due(sessions, INTERVAL)

    assert claim is not None
    assert claim.competitor_id == "new"
    assert claim.previous_due == FRONT_OF_QUEUE


async def test_two_workers_never_claim_the_same_competitor(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    await add(sessions, "a", now - timedelta(minutes=10))
    await add(sessions, "b", now - timedelta(minutes=1))

    # Another worker is mid-claim on "a": its row lock is held until that transaction ends.
    async with sessions() as other_worker, other_worker.begin():
        await other_worker.execute(
            select(Competitor.id).where(Competitor.id == "a").with_for_update()
        )
        claim = await claim_next_due(sessions, INTERVAL)

    assert claim is not None
    assert claim.competitor_id == "b"
    assert await next_poll_at(sessions, "a") == now - timedelta(minutes=10)


async def test_restore_due_makes_it_most_overdue_again(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    await add(sessions, "a", now - timedelta(minutes=10))
    await add(sessions, "b", now - timedelta(minutes=1))
    claim = await claim_next_due(sessions, INTERVAL)
    assert claim is not None and claim.competitor_id == "a"

    await restore_due(sessions, claim)

    assert await next_poll_at(sessions, "a") == now - timedelta(minutes=10)
    again = await claim_next_due(sessions, INTERVAL)
    assert again is not None and again.competitor_id == "a"


async def test_restore_due_keeps_an_earlier_due_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    await add(sessions, "a", now - timedelta(minutes=10))
    claim = await claim_next_due(sessions, INTERVAL)
    assert claim is not None
    # Removed and re-added while the poll was in flight: it went back to the front of the queue.
    async with sessions.begin() as session:
        competitor = await session.get_one(Competitor, "a")
        competitor.next_poll_at = FRONT_OF_QUEUE

    await restore_due(sessions, claim)

    assert await next_poll_at(sessions, "a") == FRONT_OF_QUEUE
