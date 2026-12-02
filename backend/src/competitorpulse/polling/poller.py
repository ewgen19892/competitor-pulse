"""The polling loop: claim the most overdue competitor, pace the request, fetch, record."""

import asyncio
import logging
from collections.abc import Coroutine
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.polling.claim import Claim, claim_next_due, restore_due
from competitorpulse.polling.record import record_poll
from competitorpulse.source.client import ListingSource, RateLimited
from competitorpulse.source.ratelimit import AdaptiveRateLimiter

logger = logging.getLogger(__name__)


async def _sleep_unless_stopped(stop: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def _unless_stopped[T](stop: asyncio.Event, coro: Coroutine[Any, Any, T]) -> T | None:
    """The coroutine's result, or None if `stop` was set before it finished.

    A result that arrives despite the cancellation is still returned, so an acquired
    semaphore permit is never lost.
    """
    work = asyncio.create_task(coro)
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopped.cancel()
        work.cancel()
    with suppress(asyncio.CancelledError):
        await work
    return None if work.cancelled() else work.result()


class Poller:
    IDLE_SECONDS: Final = 0.5
    ERROR_BACKOFF_SECONDS: Final = 1.0
    SHUTDOWN_GRACE_SECONDS: Final = 10.0

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        source: ListingSource,
        limiter: AdaptiveRateLimiter,
        interval_seconds: float,
        retry_base_seconds: float,
        max_concurrency: int,
        summary_wake: asyncio.Event,
    ) -> None:
        self._sessions = sessions
        self._source = source
        self._limiter = limiter
        self._interval_seconds = interval_seconds
        self._retry_base_seconds = retry_base_seconds
        self._slots = asyncio.Semaphore(max_concurrency)
        self._summary_wake = summary_wake
        self._polls: set[asyncio.Task[None]] = set()

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("Poller started")
        try:
            while not stop.is_set():
                await self._claim_and_start(stop)
        except asyncio.CancelledError:
            await self._cancel_polls(set(self._polls))
            raise
        await self._drain()
        logger.info("Poller stopped")

    async def _claim_and_start(self, stop: asyncio.Event) -> None:
        try:
            claim = await claim_next_due(self._sessions, self._interval_seconds)
        except Exception:
            logger.exception("Claiming the next competitor failed")
            await _sleep_unless_stopped(stop, self.ERROR_BACKOFF_SECONDS)
            return
        if claim is None:
            await _sleep_unless_stopped(stop, self.IDLE_SECONDS)
            return

        # Slot first: a grant taken while every slot is busy would go stale, and the request
        # behind it would then start right next to the following one.
        if await _unless_stopped(stop, self._slots.acquire()) is None:
            await self._give_back(claim)
            return
        started_at = await _unless_stopped(stop, self._limiter.acquire())
        if started_at is None:
            self._slots.release()
            await self._give_back(claim)
            return
        poll = asyncio.create_task(self._poll(claim, started_at))
        self._polls.add(poll)
        poll.add_done_callback(self._polls.discard)

    async def _give_back(self, claim: Claim) -> None:
        """Shutting down before the fetch began: the claim must not cost a whole interval."""
        try:
            await restore_due(self._sessions, claim)
        except Exception:
            logger.exception("Restoring the due time of %s failed", claim.competitor_id)

    async def _poll(self, claim: Claim, started_at: float) -> None:
        competitor_id = claim.competitor_id
        try:
            result = await self._source.fetch(competitor_id)
            fetched_at = datetime.now(UTC)
            if isinstance(result, RateLimited):
                # Pause everyone first; the database write can wait.
                self._limiter.on_rate_limited(result.retry_after, started_at)
                await restore_due(self._sessions, claim)
                logger.info(
                    "Poll of %s rate limited, backing off for %.2fs",
                    competitor_id,
                    result.retry_after,
                )
                return
            recorded = await record_poll(
                self._sessions,
                competitor_id,
                result,
                fetched_at,
                interval_seconds=self._interval_seconds,
                retry_base_seconds=self._retry_base_seconds,
            )
            if recorded is None:
                logger.debug("Poll of %s discarded: the competitor was removed", competitor_id)
            elif recorded.changed:
                logger.info("Listing of %s changed", competitor_id)
            elif recorded.outcome not in ("ok", "not_found"):
                logger.info("Poll of %s failed: %s", competitor_id, recorded.outcome)
            else:
                logger.debug("Poll of %s: %s, unchanged", competitor_id, recorded.outcome)
            if recorded is not None and recorded.summary_pending:
                self._summary_wake.set()
        except Exception:
            # The competitor keeps the next poll time set at claim, so it is simply polled again.
            logger.exception("Poll of %s failed with an error", competitor_id)
        finally:
            self._slots.release()

    async def _drain(self) -> None:
        if not self._polls:
            return
        _, late = await asyncio.wait(set(self._polls), timeout=self.SHUTDOWN_GRACE_SECONDS)
        if late:
            logger.info("Cancelling %d polls still in flight", len(late))
            await self._cancel_polls(late)

    @staticmethod
    async def _cancel_polls(polls: set[asyncio.Task[None]]) -> None:
        for poll in polls:
            poll.cancel()
        await asyncio.gather(*polls, return_exceptions=True)
