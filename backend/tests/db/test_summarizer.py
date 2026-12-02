import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor, ListingVersion, Snapshot
from competitorpulse.summaries.budget import llm_calls_on, next_utc_midnight
from competitorpulse.summaries.llm_client import ChatMessage, LlmFailure, LlmResult, LlmSuccess
from competitorpulse.summaries.summarizer import Summarizer

TIMEOUT = 5.0
SUMMARY = "The price dropped from $39/mo to $29/mo."
TITLE = "Acme Analytics"


class FakeLlm:
    """Answers with scripted results (a success once the script runs out) and records each call."""

    def __init__(self, script: Sequence[LlmResult] = (), *, delay: float = 0.0) -> None:
        self._script = list(script)
        self._delay = delay
        self.calls: list[Sequence[ChatMessage]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def complete(self, messages: Sequence[ChatMessage]) -> LlmResult:
        self.calls.append(messages)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
            return self._script.pop(0) if self._script else LlmSuccess(SUMMARY)
        finally:
            self.in_flight -= 1

    def competitors_called(self) -> list[str]:
        return [messages[1]["content"].split('"')[1] for messages in self.calls]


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


def make_summarizer(
    sessions: object,
    llm: FakeLlm,
    *,
    cap: int = 100,
    max_attempts: int = 3,
    max_concurrency: int = 4,
) -> tuple[Summarizer, asyncio.Event]:
    wake = asyncio.Event()
    summarizer = Summarizer(
        sessions=sessions,  # type: ignore[arg-type]
        llm=llm,
        daily_cap=cap,
        max_attempts=max_attempts,
        max_concurrency=max_concurrency,
        max_age_hours=24,
        lease_seconds=45,
        wake=wake,
    )
    return summarizer, wake


async def add_competitor(
    sessions: async_sessionmaker[AsyncSession], competitor_id: str = "acme"
) -> tuple[int, int]:
    """A tracked competitor with two listing versions; returns their ids, older first."""
    async with sessions.begin() as session:
        session.add(Competitor(id=competitor_id))
        versions = [
            ListingVersion(
                competitor_id=competitor_id,
                content_hash=f"hash-{price}",
                first_seen_at=datetime(2026, 12, 1, tzinfo=UTC),
                title=TITLE,
                tagline="Dashboards and reports",
                description="Track every metric that matters to your team.",
                price_display=price,
                price_key=price,
            )
            for price in ("$39/mo", "$29/mo")
        ]
        session.add_all(versions)
        await session.flush()
        return versions[0].id, versions[1].id


async def add_pending(
    sessions: async_sessionmaker[AsyncSession],
    competitor_id: str,
    versions: tuple[int, int],
    *,
    age: timedelta = timedelta(minutes=1),
    **summary: Any,
) -> int:
    """A changed snapshot as a poll commits it, with its summary still to be written."""
    async with sessions.begin() as session:
        snapshot = Snapshot(
            competitor_id=competitor_id,
            fetched_at=func.now() - age,
            outcome="ok",
            version_id=versions[1],
            changed=True,
            change_kind="content",
            prev_version_id=versions[0],
            changed_fields=[{"field": "price", "from": "$39/mo", "to": "$29/mo"}],
            summary_status="pending",
            summary_reason="queued",
            summary_next_attempt_at=func.now(),
        )
        for name, value in summary.items():
            setattr(snapshot, name, value)
        session.add(snapshot)
        await session.flush()
        return snapshot.id


async def get(sessions: async_sessionmaker[AsyncSession], snapshot_id: int) -> Snapshot:
    async with sessions() as session:
        return await session.get_one(Snapshot, snapshot_id)


async def set_values(
    sessions: async_sessionmaker[AsyncSession], model: Any, key: object, **values: Any
) -> None:
    async with sessions.begin() as session:
        await session.execute(update(model).where(model.id == key).values(**values))


async def make_due(sessions: async_sessionmaker[AsyncSession], snapshot_id: int) -> None:
    """As if the lease or backoff had run out."""
    await set_values(
        sessions,
        Snapshot,
        snapshot_id,
        summary_next_attempt_at=func.now() - timedelta(seconds=1),
    )


async def db_now(sessions: async_sessionmaker[AsyncSession]) -> datetime:
    async with sessions() as session:
        now = await session.scalar(select(func.now()))
    assert now is not None
    return now


async def usage(sessions: async_sessionmaker[AsyncSession]) -> int:
    day: date = (await db_now(sessions)).astimezone(UTC).date()
    async with sessions() as session:
        return await llm_calls_on(session, day)


def near(actual: datetime | None, expected: datetime) -> bool:
    return actual is not None and abs(actual - expected) < timedelta(seconds=5)


async def eventually(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not await condition():
            await asyncio.sleep(0.01)


async def all_ready(sessions: async_sessionmaker[AsyncSession], ids: Sequence[int]) -> bool:
    return all([(await get(sessions, i)).summary_status == "ready" for i in ids])


@asynccontextmanager
async def running(summarizer: Summarizer, stop: asyncio.Event) -> AsyncIterator[None]:
    """Run the loop for the body, then stop it and wait for it, however the body ended."""
    run = asyncio.create_task(summarizer.run(stop))
    try:
        yield
    finally:
        stop.set()
        async with asyncio.timeout(TIMEOUT):
            await run


async def test_success_stores_the_summary(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary == SUMMARY
    assert row.summary_status == "ready"
    assert row.summary_source == "llm"
    assert row.summary_reason is None
    assert row.summary_detail is None
    assert row.summary_next_attempt_at is None
    assert row.summary_attempts == 1
    assert await usage(sessions) == 1
    [messages] = llm.calls
    assert f'"acme" ({TITLE})' in messages[1]["content"]
    assert 'price: "$39/mo" -> "$29/mo"' in messages[1]["content"]


async def test_only_summary_columns_change(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    columns = [column.key for column in Snapshot.__table__.columns]
    others = [name for name in columns if not name.startswith("summary")]
    before = await get(sessions, snapshot_id)
    summarizer, _ = make_summarizer(sessions, FakeLlm())

    await summarizer.run_once()

    after = await get(sessions, snapshot_id)
    assert {name: getattr(after, name) for name in others} == {
        name: getattr(before, name) for name in others
    }
    assert after.summary_status != before.summary_status


async def test_newest_pending_is_processed_first(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add_pending(sessions, "older", await add_competitor(sessions, "older"))
    await add_pending(sessions, "newer", await add_competitor(sessions, "newer"))
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 2

    assert llm.competitors_called() == ["newer", "older"]


async def test_timeout_is_retried_with_backoff_then_fails(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    timeout = LlmFailure("llm_timeout", "no response within 15s", True)
    llm = FakeLlm([timeout, timeout, timeout])
    summarizer, _ = make_summarizer(sessions, llm, max_attempts=3)

    for attempt, backoff in ((1, 30), (2, 120)):
        assert await summarizer.run_once() == 0
        row = await get(sessions, snapshot_id)
        assert row.summary_status == "pending"
        assert row.summary_reason == "retry_scheduled"
        assert row.summary_detail == "no response within 15s"
        assert row.summary_attempts == attempt
        assert near(
            row.summary_next_attempt_at, await db_now(sessions) + timedelta(seconds=backoff)
        )
        # Not due yet: a second pass leaves it alone.
        assert await summarizer.run_once() == 0
        assert len(llm.calls) == attempt
        await make_due(sessions, snapshot_id)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "failed"
    assert row.summary_reason == "llm_timeout"
    assert row.summary_detail == "no response within 15s"
    assert row.summary_next_attempt_at is None
    assert row.summary is None
    assert row.summary_attempts == 3
    assert await usage(sessions) == 3
    assert len(llm.calls) == 3


async def test_unusable_output_ends_as_llm_unusable_output(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    llm = FakeLlm([LlmFailure("llm_unusable_output", "empty content", True)])
    summarizer, _ = make_summarizer(sessions, llm, max_attempts=1)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "failed"
    assert row.summary_reason == "llm_unusable_output"
    assert row.summary_detail == "empty content"
    assert row.summary_attempts == 1
    assert row.summary_next_attempt_at is None


async def test_permanent_error_fails_at_once(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    llm = FakeLlm([LlmFailure("llm_error", "HTTP 401", False)])
    summarizer, _ = make_summarizer(sessions, llm, max_attempts=3)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "failed"
    assert row.summary_reason == "llm_error"
    assert row.summary_detail == "HTTP 401"
    assert row.summary_attempts == 1
    assert row.summary_next_attempt_at is None
    assert await usage(sessions) == 1


async def test_known_transition_is_reused_without_a_call(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    versions = await add_competitor(sessions)
    await add_pending(
        sessions,
        "acme",
        versions,
        age=timedelta(hours=2),
        summary="Earlier summary.",
        summary_status="ready",
        summary_source="llm",
        summary_reason=None,
        summary_next_attempt_at=None,
        summary_attempts=1,
    )
    snapshot_id = await add_pending(sessions, "acme", versions)
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary == "Earlier summary."
    assert row.summary_status == "ready"
    assert row.summary_source == "reused"
    assert row.summary_reason is None
    assert row.summary_next_attempt_at is None
    assert row.summary_attempts == 0
    assert await usage(sessions) == 0
    assert llm.calls == []


async def test_cap_defers_every_due_summary_to_midnight(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    older = await add_pending(sessions, "older", await add_competitor(sessions, "older"))
    newer = await add_pending(sessions, "newer", await add_competitor(sessions, "newer"))
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm, cap=1)

    assert await summarizer.run_once() == 1

    assert (await get(sessions, newer)).summary_status == "ready"
    row = await get(sessions, older)
    assert row.summary_status == "pending"
    assert row.summary_reason == "daily_cap_reached"
    assert row.summary_detail is None
    assert row.summary_next_attempt_at == next_utc_midnight(await db_now(sessions))
    assert await usage(sessions) == 1
    assert llm.competitors_called() == ["newer"]


async def test_deferred_summary_runs_after_the_cap_resets(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    capped, _ = make_summarizer(sessions, FakeLlm(), cap=0)
    assert await capped.run_once() == 0
    assert (await get(sessions, snapshot_id)).summary_reason == "daily_cap_reached"

    await make_due(sessions, snapshot_id)
    summarizer, _ = make_summarizer(sessions, FakeLlm(), cap=1)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "ready"
    assert row.summary_reason is None
    assert row.summary == SUMMARY


async def test_stale_pending_summary_expires(sessions: async_sessionmaker[AsyncSession]) -> None:
    stale = await add_pending(
        sessions, "acme", await add_competitor(sessions), age=timedelta(hours=25)
    )
    removed_versions = await add_competitor(sessions, "removed")
    stale_of_removed = await add_pending(
        sessions, "removed", removed_versions, age=timedelta(hours=25)
    )
    await set_values(sessions, Competitor, "removed", removed_at=func.now())
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 2

    for snapshot_id in (stale, stale_of_removed):
        row = await get(sessions, snapshot_id)
        assert row.summary_status == "failed"
        assert row.summary_reason == "expired"
        assert row.summary_next_attempt_at is None
        assert row.summary_attempts == 0
    assert llm.calls == []
    assert await usage(sessions) == 0


async def test_removed_competitor_is_skipped(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    await set_values(sessions, Competitor, "acme", removed_at=func.now())
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 0

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "pending"
    assert row.summary_reason == "queued"
    assert row.summary_attempts == 0
    assert llm.calls == []


async def test_restored_competitor_resumes(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    await set_values(sessions, Competitor, "acme", removed_at=func.now())
    summarizer, _ = make_summarizer(sessions, FakeLlm())
    assert await summarizer.run_once() == 0

    await set_values(sessions, Competitor, "acme", removed_at=None)

    assert await summarizer.run_once() == 1
    assert (await get(sessions, snapshot_id)).summary_status == "ready"


async def test_expired_lease_is_claimed_again(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(
        sessions,
        "acme",
        await add_competitor(sessions),
        summary_attempts=1,
        summary_next_attempt_at=func.now() - timedelta(seconds=1),
    )
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "ready"
    assert row.summary_attempts == 2
    assert len(llm.calls) == 1


async def test_interrupted_last_attempt_fails_without_a_call(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    snapshot_id = await add_pending(
        sessions,
        "acme",
        await add_competitor(sessions),
        summary_attempts=3,
        summary_next_attempt_at=func.now() - timedelta(seconds=1),
    )
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm, max_attempts=3)

    assert await summarizer.run_once() == 1

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "failed"
    assert row.summary_reason == "llm_error"
    assert row.summary_detail == "attempt was interrupted"
    assert row.summary_attempts == 3
    assert row.summary_next_attempt_at is None
    assert llm.calls == []
    assert await usage(sessions) == 0


async def test_cap_deferral_is_not_an_attempt(sessions: async_sessionmaker[AsyncSession]) -> None:
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    llm = FakeLlm()
    summarizer, _ = make_summarizer(sessions, llm, cap=0)

    assert await summarizer.run_once() == 0

    row = await get(sessions, snapshot_id)
    assert row.summary_status == "pending"
    assert row.summary_reason == "daily_cap_reached"
    assert row.summary_attempts == 0
    assert llm.calls == []


async def test_run_processes_several_at_once(sessions: async_sessionmaker[AsyncSession]) -> None:
    ids = [
        await add_pending(sessions, name, await add_competitor(sessions, name))
        for name in ("a", "b", "c", "d")
    ]
    llm = FakeLlm(delay=0.2)
    summarizer, _ = make_summarizer(sessions, llm, max_concurrency=4)
    stop = asyncio.Event()

    started = time.monotonic()
    async with running(summarizer, stop):
        await eventually(lambda: all_ready(sessions, ids))
    elapsed = time.monotonic() - started

    assert elapsed < 0.6
    assert llm.max_in_flight == 4
    assert await usage(sessions) == 4


async def test_run_survives_a_database_error(
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(Summarizer, "ERROR_BACKOFF_SECONDS", 0.01)
    snapshot_id = await add_pending(sessions, "acme", await add_competitor(sessions))
    flaky = FlakySessions(sessions, failures=2)
    summarizer, _ = make_summarizer(flaky, FakeLlm())
    stop = asyncio.Event()

    with caplog.at_level(logging.INFO):
        async with running(summarizer, stop):
            await eventually(lambda: all_ready(sessions, [snapshot_id]))

    assert flaky.failures == 0
    errors = [r for r in caplog.records if isinstance(r.exc_info, tuple)]
    assert len(errors) == 2
    assert all(isinstance(r.exc_info[1], OperationalError) for r in errors)  # type: ignore[index]


async def test_wake_event_triggers_processing_without_waiting_for_the_tick(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Summarizer, "TICK_SECONDS", 60.0)
    versions = await add_competitor(sessions)
    summarizer, wake = make_summarizer(sessions, FakeLlm())
    # Set by the loop when a pass finds nothing due, i.e. just before it starts waiting.
    idle = asyncio.Event()
    claim = summarizer._claim

    async def observed_claim() -> object:
        claimed = await claim()
        if claimed is None:
            idle.set()
        return claimed

    monkeypatch.setattr(summarizer, "_claim", observed_claim)
    stop = asyncio.Event()

    async with running(summarizer, stop):
        async with asyncio.timeout(TIMEOUT):
            await idle.wait()
        snapshot_id = await add_pending(sessions, "acme", versions)
        wake.set()
        await eventually(lambda: all_ready(sessions, [snapshot_id]))
