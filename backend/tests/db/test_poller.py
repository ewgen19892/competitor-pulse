import asyncio
import itertools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor, Snapshot
from competitorpulse.polling.poller import Poller
from competitorpulse.polling.record import record_poll
from competitorpulse.source.client import Fetched, FetchResult, RateLimited
from competitorpulse.source.ratelimit import AdaptiveRateLimiter

INTERVAL = 900.0
RETRY_BASE = 30.0
TIMEOUT = 5.0


def listing(price: str = "$39/mo") -> Fetched:
    return Fetched(
        {
            "title": "Acme Analytics",
            "tagline": "Dashboards and reports",
            "price": price,
            "description": "Track every metric that matters to your team.",
        }
    )


class FakeSource:
    """Scripted results per competitor (a listing once the script runs out).

    With a gate, every fetch stays in flight until the gate is set.
    """

    def __init__(
        self,
        script: dict[str, list[FetchResult | Exception]] | None = None,
        *,
        gate: asyncio.Event | None = None,
        delay: float = 0.0,
        on_fetch: Callable[[str], None] | None = None,
    ) -> None:
        self._script = script or {}
        self._gate = gate
        self._delay = delay
        self._on_fetch = on_fetch
        self.calls: list[str] = []
        self.start_times: list[float] = []
        self.started = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0

    async def fetch(self, competitor_id: str) -> FetchResult:
        self.calls.append(competitor_id)
        self.start_times.append(time.monotonic())
        self.started.set()
        if self._on_fetch is not None:
            self._on_fetch(competitor_id)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._gate is not None:
                await self._gate.wait()
            if self._delay:
                await asyncio.sleep(self._delay)
            script = self._script.get(competitor_id, [])
            result = script.pop(0) if script else listing()
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            self.in_flight -= 1


class FlakySessions:
    """A sessionmaker whose first `failures` transactions fail as if the database were down."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], failures: int) -> None:
        self._sessions = sessions
        self.failures = failures

    def begin(self) -> object:
        if self.failures > 0:
            self.failures -= 1
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("database is down"))
        return self._sessions.begin()

    def __call__(self) -> AsyncSession:
        return self._sessions()


def make_poller(
    sessions: object,
    source: FakeSource,
    *,
    max_rps: float = 1000.0,
    interval: float = INTERVAL,
    max_concurrency: int = 10,
) -> tuple[Poller, AdaptiveRateLimiter, asyncio.Event]:
    limiter = AdaptiveRateLimiter(max_rps)
    summary_wake = asyncio.Event()
    poller = Poller(
        sessions=sessions,  # type: ignore[arg-type]
        source=source,
        limiter=limiter,
        interval_seconds=interval,
        retry_base_seconds=RETRY_BASE,
        max_concurrency=max_concurrency,
        summary_wake=summary_wake,
    )
    return poller, limiter, summary_wake


async def add(
    sessions: async_sessionmaker[AsyncSession],
    competitor_id: str,
    next_poll_at: datetime | None = None,
) -> None:
    async with sessions.begin() as session:
        competitor = Competitor(id=competitor_id)
        if next_poll_at is not None:
            competitor.next_poll_at = next_poll_at
        session.add(competitor)


async def snapshots(sessions: async_sessionmaker[AsyncSession]) -> list[Snapshot]:
    async with sessions() as session:
        return list(await session.scalars(select(Snapshot).order_by(Snapshot.id)))


async def next_poll_at(sessions: async_sessionmaker[AsyncSession], competitor_id: str) -> datetime:
    async with sessions() as session:
        value = await session.scalar(
            select(Competitor.next_poll_at).where(Competitor.id == competitor_id)
        )
    assert value is not None
    return value


async def db_now(sessions: async_sessionmaker[AsyncSession]) -> datetime:
    async with sessions() as session:
        now = await session.scalar(select(func.now()))
    assert now is not None
    return now


async def eventually(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not await condition():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def running(poller: Poller, stop: asyncio.Event) -> AsyncIterator[asyncio.Task[None]]:
    """Run the loop for the body, then stop it and wait for it, however the body ended.

    A timeout cancels the awaited loop, so a failing test cannot leave it polling into the next.
    """
    run = asyncio.create_task(poller.run(stop))
    try:
        yield run
    finally:
        stop.set()
        async with asyncio.timeout(TIMEOUT):
            await run


async def test_due_competitor_is_polled_and_recorded(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions, "acme")
    source = FakeSource()
    poller, _, _ = make_poller(sessions, source)
    stop = asyncio.Event()

    async with running(poller, stop):
        await eventually(lambda: _has_snapshots(sessions, 1))

    [snapshot] = await snapshots(sessions)
    assert snapshot.competitor_id == "acme"
    assert snapshot.outcome == "ok"
    assert snapshot.version_id is not None
    assert source.calls == ["acme"]
    expected_next = await db_now(sessions) + timedelta(seconds=INTERVAL)
    assert abs(await next_poll_at(sessions, "acme") - expected_next) < timedelta(seconds=5)


async def _has_snapshots(sessions: async_sessionmaker[AsyncSession], count: int) -> bool:
    return len(await snapshots(sessions)) >= count


async def test_rate_limited_poll_writes_nothing_and_restores_the_due_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    due = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    await add(sessions, "acme", due)
    stop = asyncio.Event()
    # Stopping as the fetch starts leaves exactly one poll to observe: nothing is claimed after it.
    source = FakeSource({"acme": [RateLimited(0.01)]}, on_fetch=lambda _: stop.set())
    poller, limiter, _ = make_poller(sessions, source, max_rps=5)

    async with asyncio.timeout(TIMEOUT):
        await poller.run(stop)

    assert source.calls == ["acme"]
    assert await snapshots(sessions) == []
    assert limiter.current_rps == pytest.approx(3.5)
    assert await next_poll_at(sessions, "acme") == due


async def test_fetch_exception_does_not_stop_the_loop(
    sessions: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    now = await db_now(sessions)
    await add(sessions, "broken", now - timedelta(minutes=10))
    await add(sessions, "healthy", now - timedelta(minutes=1))
    source = FakeSource({"broken": [RuntimeError("boom")]})
    poller, _, _ = make_poller(sessions, source)
    stop = asyncio.Event()

    with caplog.at_level(logging.INFO):
        async with running(poller, stop):
            await eventually(lambda: _has_snapshots(sessions, 1))

    assert source.calls == ["broken", "healthy"]
    assert [s.competitor_id for s in await snapshots(sessions)] == ["healthy"]
    failures = [r for r in caplog.records if r.exc_info and "broken" in r.getMessage()]
    assert len(failures) == 1
    assert isinstance(failures[0].exc_info[1], RuntimeError)  # type: ignore[index]


async def test_claim_error_is_survived(
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(Poller, "ERROR_BACKOFF_SECONDS", 0.01)
    await add(sessions, "acme")
    flaky = FlakySessions(sessions, failures=2)
    source = FakeSource()
    poller, _, _ = make_poller(flaky, source)
    stop = asyncio.Event()

    with caplog.at_level(logging.INFO):
        async with running(poller, stop):
            await eventually(lambda: _has_snapshots(sessions, 1))

    assert flaky.failures == 0
    assert [s.outcome for s in await snapshots(sessions)] == ["ok"]
    claim_errors = [r for r in caplog.records if isinstance(r.exc_info, tuple)]
    assert len(claim_errors) == 2
    assert all(isinstance(r.exc_info[1], OperationalError) for r in claim_errors)  # type: ignore[index]


async def test_removal_mid_flight_discards_the_result(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions, "acme")
    gate = asyncio.Event()
    source = FakeSource(gate=gate)
    poller, _, _ = make_poller(sessions, source)
    stop = asyncio.Event()

    async with running(poller, stop):
        async with asyncio.timeout(TIMEOUT):
            await source.started.wait()
        async with sessions.begin() as session:
            await session.execute(
                update(Competitor).where(Competitor.id == "acme").values(removed_at=func.now())
            )
        stop.set()
        gate.set()

    assert source.calls == ["acme"]
    assert await snapshots(sessions) == []


async def test_pending_summary_wakes_the_summariser(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions, "acme")
    baseline = await record_poll(
        sessions,
        "acme",
        listing("$39/mo"),
        datetime.now(UTC),
        interval_seconds=INTERVAL,
        retry_base_seconds=RETRY_BASE,
    )
    assert baseline is not None and not baseline.summary_pending
    async with sessions.begin() as session:
        await session.execute(
            update(Competitor)
            .where(Competitor.id == "acme")
            .values(next_poll_at=func.now() - timedelta(seconds=1))
        )
    source = FakeSource({"acme": [listing("$29/mo")]})
    poller, _, summary_wake = make_poller(sessions, source)
    stop = asyncio.Event()

    async with running(poller, stop):
        async with asyncio.timeout(TIMEOUT):
            await summary_wake.wait()

    latest = (await snapshots(sessions))[-1]
    assert latest.changed
    assert latest.summary_status == "pending"


async def test_concurrency_is_bounded(sessions: async_sessionmaker[AsyncSession]) -> None:
    for index in range(5):
        await add(sessions, f"c{index}")
    source = FakeSource(delay=0.05)
    poller, _, _ = make_poller(sessions, source, max_concurrency=2)
    stop = asyncio.Event()

    async with running(poller, stop):
        await eventually(lambda: _has_snapshots(sessions, 5))

    assert sorted(source.calls) == [f"c{index}" for index in range(5)]
    assert source.max_in_flight == 2


async def test_stop_waits_for_polls_in_flight(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions, "acme")
    gate = asyncio.Event()
    source = FakeSource(gate=gate)
    poller, _, _ = make_poller(sessions, source)
    stop = asyncio.Event()

    async with running(poller, stop) as run:
        async with asyncio.timeout(TIMEOUT):
            await source.started.wait()
        stop.set()
        await asyncio.sleep(0.05)
        assert not run.done()
        gate.set()

    assert [s.outcome for s in await snapshots(sessions)] == ["ok"]


async def test_stop_cancels_polls_that_outlast_the_grace_period(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Poller, "SHUTDOWN_GRACE_SECONDS", 0.05)
    await add(sessions, "acme")
    source = FakeSource(gate=asyncio.Event())
    poller, _, _ = make_poller(sessions, source)
    stop = asyncio.Event()

    async with running(poller, stop):
        async with asyncio.timeout(TIMEOUT):
            await source.started.wait()

    assert source.in_flight == 0
    assert await snapshots(sessions) == []


async def test_stop_while_waiting_for_a_slot_restores_the_due_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    due = now - timedelta(minutes=1)
    await add(sessions, "a", now - timedelta(minutes=10))
    await add(sessions, "b", due)
    gate = asyncio.Event()
    source = FakeSource(gate=gate)
    poller, _, _ = make_poller(sessions, source, max_concurrency=1)
    stop = asyncio.Event()

    async with running(poller, stop):
        # "b" is claimed once its due time moves; the only slot is still taken by "a".
        await eventually(lambda: _was_claimed(sessions, "b", due))
        stop.set()
        gate.set()

    assert source.calls == ["a"]
    assert await next_poll_at(sessions, "b") == due


async def _was_claimed(
    sessions: async_sessionmaker[AsyncSession], competitor_id: str, due: datetime
) -> bool:
    return await next_poll_at(sessions, competitor_id) != due


async def test_request_starts_stay_paced_while_slots_are_busy(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    for index in range(4):
        await add(sessions, f"c{index}", now - timedelta(minutes=10 - index))
    gate = asyncio.Event()
    source = FakeSource(gate=gate)
    poller, limiter, _ = make_poller(sessions, source, max_rps=10, max_concurrency=2)
    stop = asyncio.Event()

    async with running(poller, stop):
        await eventually(lambda: _started(source, 2))
        # Long enough for a limiter grant to come due while both slots are still taken.
        await asyncio.sleep(0.3)
        gate.set()
        await eventually(lambda: _has_snapshots(sessions, 4))

    assert source.calls == ["c0", "c1", "c2", "c3"]
    spacing = 1 / limiter.current_rps
    gaps = [later - earlier for earlier, later in itertools.pairwise(source.start_times)]
    assert min(gaps) >= spacing * 0.8, gaps


async def _started(source: FakeSource, count: int) -> bool:
    return len(source.calls) >= count


async def test_stop_while_waiting_for_the_limiter_restores_the_due_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = await db_now(sessions)
    due = now - timedelta(minutes=1)
    await add(sessions, "a", now - timedelta(minutes=10))
    await add(sessions, "b", due)
    source = FakeSource()
    # Two seconds between grants: "b" holds a slot and waits for the limiter when stop arrives.
    poller, _, _ = make_poller(sessions, source, max_rps=0.5)
    stop = asyncio.Event()

    async with running(poller, stop):
        await eventually(lambda: _was_claimed(sessions, "b", due))

    assert source.calls == ["a"]
    assert await next_poll_at(sessions, "b") == due
