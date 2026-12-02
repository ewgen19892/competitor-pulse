"""The summariser: the consumer of the `snapshots` outbox of pending summaries.

No transaction is held while the LLM is called. A claim pushes the row's next attempt time
forward as a lease, so a crash anywhere leaves the row to be claimed again once it runs out.
"""

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, NotRequired, TypedDict, Unpack

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor, ListingVersion, Snapshot
from competitorpulse.summaries.budget import next_utc_midnight, reserve_llm_call
from competitorpulse.summaries.llm_client import LlmFailure, LlmSuccess, SummaryModel
from competitorpulse.summaries.prompt import build_messages
from competitorpulse.types import ChangeKind, FieldChange, SummaryReason, SummarySource

logger = logging.getLogger(__name__)

# Wait before the second and third attempt; the last value covers any further attempts.
RETRY_BACKOFF_SECONDS: Final = (30.0, 120.0)

_Outcome = Literal["finished", "retrying", "capped", "lost"]


@dataclass(frozen=True, slots=True)
class _Claimed:
    id: int
    competitor_id: str
    prev_version_id: int | None
    version_id: int | None
    change_kind: ChangeKind | None
    changed_fields: list[FieldChange] | None
    attempts: int


class _SummaryUpdate(TypedDict, total=False):
    """Summary columns a pending row can be updated with."""

    summary: str
    summary_status: Literal["ready", "failed"]
    summary_source: SummarySource
    summary_reason: SummaryReason | None
    summary_detail: str | None
    summary_next_attempt_at: datetime | ColumnElement[datetime] | None


class _FinalUpdate(TypedDict):
    """The update that ends a row's pending state."""

    summary: NotRequired[str]
    summary_status: Literal["ready", "failed"]
    summary_source: NotRequired[SummarySource]
    summary_reason: SummaryReason | None
    summary_detail: str | None
    summary_next_attempt_at: None


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=RETRY_BACKOFF_SECONDS[min(attempts, len(RETRY_BACKOFF_SECONDS)) - 1])


class Summarizer:
    TICK_SECONDS: Final = 2.0
    ERROR_BACKOFF_SECONDS: Final = 1.0
    SHUTDOWN_GRACE_SECONDS: Final = 10.0

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        llm: SummaryModel,
        daily_cap: int,
        max_attempts: int,
        max_concurrency: int,
        max_age_hours: float,
        lease_seconds: float,
        wake: asyncio.Event,
    ) -> None:
        self._sessions = sessions
        self._llm = llm
        self._daily_cap = daily_cap
        self._max_attempts = max_attempts
        self._max_concurrency = max_concurrency
        self._max_age = timedelta(hours=max_age_hours)
        self._lease = timedelta(seconds=lease_seconds)
        self._wake = wake
        self._tasks: set[asyncio.Task[None]] = set()

    async def run_once(self) -> int:
        """Expire, then process due rows one at a time; the number that ended ready or failed."""
        finished = await self._expire()
        while (claimed := await self._claim()) is not None:
            outcome = await self._process(claimed)
            if outcome == "capped":
                break
            if outcome == "finished":
                finished += 1
        return finished

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("Summariser started")
        try:
            while not stop.is_set():
                try:
                    await self._start_due(stop)
                except Exception:
                    logger.exception("Summariser pass failed")
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), self.ERROR_BACKOFF_SECONDS)
                    continue
                await self._wait(stop)
        except asyncio.CancelledError:
            await self._cancel(set(self._tasks))
            raise
        await self._drain()
        logger.info("Summariser stopped")

    async def _start_due(self, stop: asyncio.Event) -> None:
        # Cleared first, so a pending row committed during this pass wakes the next one.
        self._wake.clear()
        await self._expire()
        while not stop.is_set() and len(self._tasks) < self._max_concurrency:
            claimed = await self._claim()
            if claimed is None:
                return
            task = asyncio.create_task(self._process_logged(claimed))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _wait(self, stop: asyncio.Event) -> None:
        """Until stop, a wake-up, a call finishing (a free slot) or the tick, whichever is first."""
        waiters = {asyncio.create_task(stop.wait()), asyncio.create_task(self._wake.wait())}
        try:
            await asyncio.wait(
                waiters | self._tasks,
                timeout=self.TICK_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def _drain(self) -> None:
        if not self._tasks:
            return
        _, late = await asyncio.wait(set(self._tasks), timeout=self.SHUTDOWN_GRACE_SECONDS)
        if late:
            # A cancelled attempt stays pending under its lease and is retried later.
            logger.info("Cancelling %d summaries still in flight", len(late))
            await self._cancel(late)

    @staticmethod
    async def _cancel(tasks: set[asyncio.Task[None]]) -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _process_logged(self, claimed: _Claimed) -> None:
        try:
            await self._process(claimed)
        except Exception:
            logger.exception("Summarising snapshot %d failed with an error", claimed.id)

    async def _expire(self) -> int:
        statement = (
            update(Snapshot)
            .where(
                Snapshot.summary_status == "pending",
                Snapshot.fetched_at < func.now() - self._max_age,
            )
            .values(
                summary_status="failed",
                summary_reason="expired",
                summary_detail=None,
                summary_next_attempt_at=None,
            )
            .returning(Snapshot.id)
        )
        async with self._sessions.begin() as session:
            expired = len((await session.execute(statement)).all())
        if expired:
            logger.info("%d pending summaries expired", expired)
        return expired

    async def _claim(self) -> _Claimed | None:
        """Take the newest due pending row of a tracked competitor and lease it."""
        due = (
            select(Snapshot.id)
            .join(Competitor, Competitor.id == Snapshot.competitor_id)
            .where(
                Snapshot.summary_status == "pending",
                Snapshot.summary_next_attempt_at <= func.now(),
                Competitor.removed_at.is_(None),
            )
            .order_by(Snapshot.id.desc())
            .limit(1)
            .with_for_update(of=Snapshot, skip_locked=True)
            .cte("due")
        )
        statement = (
            update(Snapshot)
            .where(Snapshot.id == due.c.id)
            .values(summary_next_attempt_at=func.now() + self._lease)
            .returning(
                Snapshot.id,
                Snapshot.competitor_id,
                Snapshot.prev_version_id,
                Snapshot.version_id,
                Snapshot.change_kind,
                Snapshot.changed_fields,
                Snapshot.summary_attempts,
            )
        )
        async with self._sessions.begin() as session:
            result = await session.execute(
                statement, execution_options={"synchronize_session": False}
            )
            row = result.one_or_none()
        if row is None:
            return None
        return _Claimed(
            id=row.id,
            competitor_id=row.competitor_id,
            prev_version_id=row.prev_version_id,
            version_id=row.version_id,
            change_kind=row.change_kind,
            changed_fields=row.changed_fields,
            attempts=row.summary_attempts,
        )

    async def _process(self, claimed: _Claimed) -> _Outcome:
        if claimed.attempts >= self._max_attempts:
            # The worker died during the last attempt; the budget for it is already spent.
            return await self._fail(claimed, "llm_error", "attempt was interrupted")
        if claimed.version_id is None or claimed.change_kind is None or not claimed.changed_fields:
            return await self._fail(claimed, "llm_error", "nothing to summarise")

        reused = await self._reuse(claimed)
        if reused is not None:
            return reused

        if not await reserve_llm_call(self._sessions, self._daily_cap):
            await self._defer_to_midnight(claimed)
            return "capped"
        attempts = await self._count_attempt(claimed)
        if attempts is None:
            return "lost"

        title = await self._title(claimed.version_id)
        messages = build_messages(
            claimed.competitor_id, title, claimed.change_kind, claimed.changed_fields
        )
        result = await self._llm.complete(messages)

        match result:
            case LlmSuccess(text):
                return await self._finish(
                    claimed,
                    summary=text,
                    summary_status="ready",
                    summary_source="llm",
                    summary_reason=None,
                    summary_detail=None,
                    summary_next_attempt_at=None,
                )
            case LlmFailure(reason, detail, retryable) if retryable and (
                attempts < self._max_attempts
            ):
                stored = await self._store(
                    claimed.id,
                    summary_reason="retry_scheduled",
                    summary_detail=detail,
                    summary_next_attempt_at=func.now() + _backoff(attempts),
                )
                if not stored:
                    return "lost"
                logger.info(
                    "Summary of snapshot %d: attempt %d failed (%s, %s); retry scheduled",
                    claimed.id,
                    attempts,
                    reason,
                    detail,
                )
                return "retrying"
            case LlmFailure(reason, detail, _):
                return await self._fail(claimed, reason, detail)

    async def _reuse(self, claimed: _Claimed) -> _Outcome | None:
        """Copy the summary of the same transition, if one is known; None when there is none."""
        async with self._sessions.begin() as session:
            known = await session.scalar(
                select(Snapshot.summary)
                .where(
                    Snapshot.competitor_id == claimed.competitor_id,
                    Snapshot.prev_version_id == claimed.prev_version_id,
                    Snapshot.version_id == claimed.version_id,
                    Snapshot.change_kind == claimed.change_kind,
                    Snapshot.summary_status == "ready",
                    Snapshot.summary_source.in_(("llm", "reused")),
                    Snapshot.summary.is_not(None),
                )
                .order_by(Snapshot.id.desc())
                .limit(1)
            )
        if known is None:
            return None
        return await self._finish(
            claimed,
            summary=known,
            summary_status="ready",
            summary_source="reused",
            summary_reason=None,
            summary_detail=None,
            summary_next_attempt_at=None,
        )

    async def _title(self, version_id: int) -> str:
        async with self._sessions.begin() as session:
            return (await session.get_one(ListingVersion, version_id)).title

    async def _defer_to_midnight(self, claimed: _Claimed) -> None:
        async with self._sessions.begin() as session:
            now = (await session.execute(select(func.now()))).scalar_one()
            deferred = await session.execute(
                update(Snapshot)
                .where(
                    Snapshot.summary_status == "pending",
                    or_(Snapshot.summary_next_attempt_at <= now, Snapshot.id == claimed.id),
                )
                .values(
                    summary_reason="daily_cap_reached",
                    summary_detail=None,
                    summary_next_attempt_at=next_utc_midnight(now),
                )
                .returning(Snapshot.id),
                execution_options={"synchronize_session": False},
            )
            count = len(deferred.all())
        logger.info("Daily LLM call cap reached; %d summaries deferred to 00:00 UTC", count)

    async def _count_attempt(self, claimed: _Claimed) -> int | None:
        """Committed before the call, so an attempt interrupted by a crash still counts."""
        async with self._sessions.begin() as session:
            return await session.scalar(
                update(Snapshot)
                .where(Snapshot.id == claimed.id, Snapshot.summary_status == "pending")
                .values(summary_attempts=Snapshot.summary_attempts + 1)
                .returning(Snapshot.summary_attempts),
                execution_options={"synchronize_session": False},
            )

    async def _fail(self, claimed: _Claimed, reason: SummaryReason, detail: str) -> _Outcome:
        return await self._finish(
            claimed,
            summary_status="failed",
            summary_reason=reason,
            summary_detail=detail,
            summary_next_attempt_at=None,
        )

    async def _finish(self, claimed: _Claimed, **values: Unpack[_FinalUpdate]) -> _Outcome:
        if not await self._store(claimed.id, **values):
            return "lost"
        if values["summary_status"] == "ready":
            logger.info(
                "Summary of snapshot %d is ready (%s)", claimed.id, values.get("summary_source")
            )
        else:
            logger.info(
                "Summary of snapshot %d failed: %s (%s)",
                claimed.id,
                values["summary_reason"],
                values["summary_detail"],
            )
        return "finished"

    async def _store(self, snapshot_id: int, **values: Unpack[_SummaryUpdate]) -> bool:
        async with self._sessions.begin() as session:
            return await self._update_pending(session, snapshot_id, **values)

    @staticmethod
    async def _update_pending(
        session: AsyncSession, snapshot_id: int, **values: Unpack[_SummaryUpdate]
    ) -> bool:
        """Only a row still pending: it may have expired while the LLM was answering."""
        result = await session.execute(
            update(Snapshot)
            .where(Snapshot.id == snapshot_id, Snapshot.summary_status == "pending")
            .values(**values)
            .returning(Snapshot.id),
            execution_options={"synchronize_session": False},
        )
        return result.one_or_none() is not None
