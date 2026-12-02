import asyncio

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from competitorpulse.worker import WORKER_LOCK_KEY, worker_lock

TIMEOUT = 5.0


async def try_lock(connection: AsyncConnection) -> bool:
    return bool(await connection.scalar(select(func.pg_try_advisory_lock(WORKER_LOCK_KEY))))


async def unlock(connection: AsyncConnection) -> None:
    await connection.scalar(select(func.pg_advisory_unlock(WORKER_LOCK_KEY)))


async def test_second_worker_does_not_get_the_lock(engine: AsyncEngine) -> None:
    async with (
        asyncio.timeout(TIMEOUT),
        worker_lock(engine, asyncio.Event()) as acquired,
        engine.connect() as other,
    ):
        assert acquired
        assert not await try_lock(other)


async def test_lock_is_released_on_exit(engine: AsyncEngine) -> None:
    async with asyncio.timeout(TIMEOUT):
        async with worker_lock(engine, asyncio.Event()) as acquired:
            assert acquired
        async with engine.connect() as other:
            assert await try_lock(other)
            await unlock(other)


async def test_waiting_for_the_lock_stops_when_asked(engine: AsyncEngine) -> None:
    stop = asyncio.Event()

    async def hold_lock_as_standby() -> bool:
        async with worker_lock(engine, stop, retry_seconds=0.05) as acquired:
            return acquired

    async with engine.connect() as other:
        assert await try_lock(other)
        try:
            standby = asyncio.create_task(hold_lock_as_standby())
            await asyncio.sleep(0.2)
            assert not standby.done()
            stop.set()
            async with asyncio.timeout(1.0):
                assert await standby is False
        finally:
            await unlock(other)


async def test_lock_connection_lost_before_exit_is_logged_not_raised(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with asyncio.timeout(TIMEOUT):
        async with worker_lock(engine, asyncio.Event()) as acquired:
            assert acquired
            async with engine.connect() as other:
                await other.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_locks"
                        " WHERE locktype = 'advisory' AND granted"
                    )
                )

    assert "Worker lock connection was lost" in caplog.text
    async with engine.connect() as other:
        assert await try_lock(other)
        await unlock(other)
