import asyncio
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import LlmUsage
from competitorpulse.summaries.budget import llm_calls_on, next_utc_midnight, reserve_llm_call

DAY = date(2026, 12, 2)


async def calls_on(sessions: async_sessionmaker[AsyncSession], day: date) -> int:
    async with sessions() as session:
        return await llm_calls_on(session, day)


async def db_today(sessions: async_sessionmaker[AsyncSession]) -> date:
    async with sessions() as session:
        now = await session.scalar(select(func.now()))
    assert now is not None
    return now.astimezone(UTC).date()


async def test_first_reservation_of_a_day_creates_the_row(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    today = await db_today(sessions)
    assert await calls_on(sessions, today) == 0

    assert await reserve_llm_call(sessions, 5)

    assert await calls_on(sessions, today) == 1


async def test_reservations_stop_at_the_cap(sessions: async_sessionmaker[AsyncSession]) -> None:
    results = [await reserve_llm_call(sessions, 3, today=DAY) for _ in range(4)]

    assert results == [True, True, True, False]
    assert await calls_on(sessions, DAY) == 3


async def test_cap_holds_under_concurrency(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            *(reserve_llm_call(sessions, 5, today=DAY) for _ in range(20))
        )

    assert results.count(True) == 5
    assert await calls_on(sessions, DAY) == 5


async def test_zero_cap_never_reserves(sessions: async_sessionmaker[AsyncSession]) -> None:
    assert not await reserve_llm_call(sessions, 0, today=DAY)

    async with sessions() as session:
        spent = await session.scalar(select(func.count()).where(LlmUsage.calls > 0))
    assert spent == 0


async def test_a_new_day_starts_from_zero(sessions: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(2):
        assert await reserve_llm_call(sessions, 2, today=DAY)
    assert not await reserve_llm_call(sessions, 2, today=DAY)

    assert await reserve_llm_call(sessions, 2, today=date(2026, 12, 3))

    assert await calls_on(sessions, DAY) == 2
    assert await calls_on(sessions, date(2026, 12, 3)) == 1


def test_next_utc_midnight() -> None:
    assert next_utc_midnight(datetime(2026, 12, 2, 23, 59, 59, tzinfo=UTC)) == datetime(
        2026, 12, 3, tzinfo=UTC
    )
    assert next_utc_midnight(datetime(2026, 12, 2, 0, 0, 0, tzinfo=UTC)) == datetime(
        2026, 12, 3, tzinfo=UTC
    )
