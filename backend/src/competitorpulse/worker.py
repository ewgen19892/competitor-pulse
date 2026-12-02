"""The worker process: the poller and the summariser, run by exactly one worker at a time."""

import asyncio
import logging
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from competitorpulse.config import Settings
from competitorpulse.db.engine import create_engine, create_sessionmaker
from competitorpulse.polling.poller import Poller
from competitorpulse.source.client import SourceClient, build_source_http_client
from competitorpulse.source.ratelimit import AdaptiveRateLimiter
from competitorpulse.summaries.llm_client import LlmClient, build_llm_http_client
from competitorpulse.summaries.summarizer import Summarizer

# Not __name__: run with `python -m` that is "__main__", which says nothing in the logs.
logger = logging.getLogger("competitorpulse.worker")

WORKER_LOCK_KEY: Final = 4012_4002_4001  # arbitrary constant for pg_try_advisory_lock
# Beyond the LLM timeout, so a call still in flight never loses its row to another claim.
LEASE_MARGIN_SECONDS: Final = 30.0


@asynccontextmanager
async def worker_lock(
    engine: AsyncEngine, stop: asyncio.Event, retry_seconds: float = 5.0
) -> AsyncIterator[bool]:
    """Hold the worker advisory lock for the life of the context.

    A session-level lock lives as long as its connection, so one connection is kept open
    throughout. Autocommit keeps that connection from idling inside a transaction.
    Yields True once the lock is held, or False if `stop` was set before that.
    """
    connection = await engine.connect()
    try:
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        acquired = False
        while not stop.is_set():
            acquired = bool(
                await connection.scalar(select(func.pg_try_advisory_lock(WORKER_LOCK_KEY)))
            )
            if acquired:
                break
            logger.info("Another worker holds the lock; waiting")
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), retry_seconds)
        if not acquired:
            yield False
            return
        logger.info("Worker lock acquired")
        try:
            yield True
        finally:
            # Pooled connections survive close, and the lock would survive with them.
            try:
                await connection.scalar(select(func.pg_advisory_unlock(WORKER_LOCK_KEY)))
            except DBAPIError:
                # The lock died with its connection, so there is nothing left to release.
                logger.warning("Worker lock connection was lost; the lock went with it")
    finally:
        await connection.close()


async def _run_loops(
    stop: asyncio.Event, *loops: Callable[[asyncio.Event], Awaitable[None]]
) -> None:
    """Run the loops together; when any ends or fails, `stop` winds the others down.

    Not a TaskGroup: that would cancel the others mid-work instead of letting them drain.
    """

    async def until_done(loop: Callable[[asyncio.Event], Awaitable[None]]) -> None:
        try:
            await loop(stop)
        finally:
            stop.set()

    results = await asyncio.gather(*(until_done(loop) for loop in loops), return_exceptions=True)
    errors = [result for result in results if isinstance(result, Exception)]
    if errors:
        raise ExceptionGroup("worker loops failed", errors)


async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    http = build_source_http_client(
        settings.source_base_url, settings.source_timeout_seconds, settings.poll_max_concurrency
    )
    llm_http = build_llm_http_client(
        settings.llm_base_url, settings.llm_api_key, settings.llm_timeout_seconds
    )
    try:
        sessions = create_sessionmaker(engine)
        summary_wake = asyncio.Event()
        poller = Poller(
            sessions=sessions,
            source=SourceClient(http, settings.source_timeout_seconds),
            limiter=AdaptiveRateLimiter(settings.source_max_rps),
            interval_seconds=settings.poll_interval_seconds,
            retry_base_seconds=settings.poll_retry_base_seconds,
            max_concurrency=settings.poll_max_concurrency,
            summary_wake=summary_wake,
        )
        summarizer = Summarizer(
            sessions=sessions,
            llm=LlmClient(llm_http, settings.llm_model, settings.llm_timeout_seconds),
            daily_cap=settings.llm_daily_call_cap,
            max_attempts=settings.llm_max_attempts,
            max_concurrency=settings.llm_max_concurrency,
            max_age_hours=settings.summary_max_age_hours,
            lease_seconds=settings.llm_timeout_seconds + LEASE_MARGIN_SECONDS,
            wake=summary_wake,
        )
        async with worker_lock(engine, stop) as acquired:
            if acquired:
                await _run_loops(stop, poller.run, summarizer.run)
    finally:
        await llm_http.aclose()
        await http.aclose()
        await engine.dispose()


async def _serve(settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    logger.info("Worker started")
    await run_worker(settings, stop)
    logger.info("Worker stopped")


def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(_serve(settings))


if __name__ == "__main__":
    main()
