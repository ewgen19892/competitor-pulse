"""The hard daily cap on LLM calls, counted per UTC day in `llm_usage`."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import Date, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import LlmUsage


async def reserve_llm_call(
    sessions: async_sessionmaker[AsyncSession], cap: int, *, today: date | None = None
) -> bool:
    """Take one unit of the day's budget; False if the cap is reached.

    One upsert, committed on its own: the conditional update makes concurrent reservations
    queue on the day's row, so the cap holds however many run at once. Never refunded.
    """
    if cap <= 0:
        return False
    day = cast(func.timezone("UTC", func.now()), Date) if today is None else today
    statement = (
        insert(LlmUsage)
        .values(day=day, calls=1)
        .on_conflict_do_update(
            index_elements=[LlmUsage.day],
            set_={"calls": LlmUsage.calls + 1},
            where=LlmUsage.calls < cap,
        )
        .returning(LlmUsage.calls)
    )
    async with sessions.begin() as session:
        calls = (await session.execute(statement)).scalar_one_or_none()
    return calls is not None


async def llm_calls_on(session: AsyncSession, day: date) -> int:
    calls = await session.scalar(select(LlmUsage.calls).where(LlmUsage.day == day))
    return calls or 0


def next_utc_midnight(now: datetime) -> datetime:
    tomorrow = now.astimezone(UTC).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(), tzinfo=UTC)
