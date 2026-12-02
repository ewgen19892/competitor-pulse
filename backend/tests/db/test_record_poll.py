import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.db.models import Competitor, ListingVersion, Snapshot
from competitorpulse.domain.change import DELISTED_SUMMARY, RELISTED_SUMMARY
from competitorpulse.polling.record import RecordedPoll, record_poll
from competitorpulse.source.client import Fetched, FetchFailed, NotFound
from tests.support.source_variants import noisy_payload, price_variants, text_variants

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
INTERVAL = 900.0
RETRY_BASE = 30.0

TITLE = "Acme Analytics"
TAGLINE = "Dashboards & reports"
DESCRIPTION = "Track every metric that matters to your team."


def listing(
    *,
    title: str = TITLE,
    tagline: str = TAGLINE,
    price: str = "$39/mo",
    description: str = DESCRIPTION,
    seed: int = 0,
) -> Fetched:
    return Fetched(
        noisy_payload(
            "acme", title=title, tagline=tagline, price=price, description=description, seed=seed
        )
    )


async def add(sessions: async_sessionmaker[AsyncSession], competitor_id: str = "acme") -> None:
    async with sessions.begin() as session:
        session.add(Competitor(id=competitor_id))


async def poll(
    sessions: async_sessionmaker[AsyncSession],
    result: Fetched | NotFound | FetchFailed,
    fetched_at: datetime = T0,
    *,
    interval: float = INTERVAL,
) -> RecordedPoll:
    recorded = await record_poll(
        sessions,
        "acme",
        result,
        fetched_at,
        interval_seconds=interval,
        retry_base_seconds=RETRY_BASE,
    )
    assert recorded is not None
    return recorded


async def competitor(sessions: async_sessionmaker[AsyncSession]) -> Competitor:
    async with sessions() as session:
        return await session.get_one(Competitor, "acme")


async def snapshots(sessions: async_sessionmaker[AsyncSession]) -> list[Snapshot]:
    async with sessions() as session:
        return list(await session.scalars(select(Snapshot).order_by(Snapshot.id)))


async def versions(sessions: async_sessionmaker[AsyncSession]) -> list[ListingVersion]:
    async with sessions() as session:
        return list(await session.scalars(select(ListingVersion).order_by(ListingVersion.id)))


async def snapshot_count(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        count = await session.scalar(select(func.count()).select_from(Snapshot))
    assert count is not None
    return count


async def test_first_listing_is_a_baseline(sessions: async_sessionmaker[AsyncSession]) -> None:
    await add(sessions)

    recorded = await poll(sessions, listing())

    [version] = await versions(sessions)
    assert (version.title, version.tagline, version.description) == (TITLE, TAGLINE, DESCRIPTION)
    assert (version.price_display, version.first_seen_at) == ("$39/mo", T0)
    [snapshot] = await snapshots(sessions)
    assert recorded == RecordedPoll(snapshot.id, "ok", changed=False, summary_pending=False)
    assert snapshot.outcome == "ok"
    assert snapshot.fetched_at == T0
    assert snapshot.version_id == version.id
    assert snapshot.prev_version_id is None
    assert snapshot.changed is False
    assert snapshot.change_kind is None
    assert snapshot.detail is None
    assert (snapshot.summary_status, snapshot.summary_reason) == ("none", "first_snapshot")
    row = await competitor(sessions)
    assert row.listed is True
    assert row.current_version_id == version.id
    assert row.last_polled_at == T0
    assert row.last_outcome == "ok"
    assert row.last_changed_at is None
    assert row.consecutive_failures == 0


async def test_noise_and_formatting_are_not_changes(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    titles = text_variants(TITLE)
    taglines = text_variants(TAGLINE)
    descriptions = text_variants(DESCRIPTION)
    prices = price_variants(39, "USD", "month")

    for i in range(30):
        await poll(
            sessions,
            listing(
                title=titles[i % len(titles)],
                tagline=taglines[(i + 1) % len(taglines)],
                description=descriptions[(i + 2) % len(descriptions)],
                price=prices[i % len(prices)],
                seed=i,
            ),
            T0 + timedelta(minutes=15 * i),
        )

    rows = await snapshots(sessions)
    [version] = await versions(sessions)
    assert len(rows) == 30
    assert all(not row.changed and row.version_id == version.id for row in rows)
    assert [row.summary_reason for row in rows] == ["first_snapshot"] + ["no_change"] * 29
    assert (await competitor(sessions)).last_changed_at is None


async def test_content_change_is_queued_for_summary(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing(price="$39/mo"))
    later = T0 + timedelta(minutes=15)

    recorded = await poll(sessions, listing(price="$29/mo", seed=1), later)

    old, new = await versions(sessions)
    snapshot = (await snapshots(sessions))[-1]
    assert recorded == RecordedPoll(snapshot.id, "ok", changed=True, summary_pending=True)
    assert snapshot.changed is True
    assert snapshot.change_kind == "content"
    assert snapshot.changed_fields == [{"field": "price", "from": "$39/mo", "to": "$29/mo"}]
    assert snapshot.version_id == new.id
    assert snapshot.prev_version_id == old.id
    assert snapshot.summary_status == "pending"
    assert snapshot.summary_reason == "queued"
    assert snapshot.summary_source is None
    assert snapshot.summary is None
    assert snapshot.summary_next_attempt_at is not None
    row = await competitor(sessions)
    assert row.current_version_id == new.id
    assert row.last_changed_at == later


async def test_same_content_seen_again_reuses_the_version_row(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing(price="$39/mo"))
    await poll(sessions, listing(price="$29/mo"), T0 + timedelta(minutes=15))
    await poll(sessions, listing(price="USD 39 per month"), T0 + timedelta(minutes=30))

    first, second = await versions(sessions)
    rows = await snapshots(sessions)
    assert [row.version_id for row in rows] == [first.id, second.id, first.id]
    assert rows[2].changed is True
    assert rows[2].prev_version_id == second.id
    assert (await competitor(sessions)).current_version_id == first.id


async def test_404_after_a_listing_is_delisted(sessions: async_sessionmaker[AsyncSession]) -> None:
    await add(sessions)
    await poll(sessions, listing())
    later = T0 + timedelta(minutes=15)

    recorded = await poll(sessions, NotFound(), later)

    [version] = await versions(sessions)
    snapshot = (await snapshots(sessions))[-1]
    assert recorded == RecordedPoll(snapshot.id, "not_found", changed=True, summary_pending=False)
    assert snapshot.outcome == "not_found"
    assert snapshot.detail is None
    assert snapshot.version_id is None
    assert snapshot.prev_version_id == version.id
    assert (snapshot.changed, snapshot.change_kind, snapshot.changed_fields) == (
        True,
        "delisted",
        None,
    )
    assert (snapshot.summary_status, snapshot.summary_source) == ("ready", "system")
    assert snapshot.summary == DELISTED_SUMMARY
    assert snapshot.summary_reason is None
    row = await competitor(sessions)
    assert row.listed is False
    assert row.current_version_id == version.id
    assert row.last_outcome == "not_found"
    assert row.last_changed_at == later


async def test_repeated_404_is_not_a_change(sessions: async_sessionmaker[AsyncSession]) -> None:
    await add(sessions)
    await poll(sessions, listing())
    await poll(sessions, NotFound(), T0 + timedelta(minutes=15))

    await poll(sessions, NotFound(), T0 + timedelta(minutes=30))

    snapshot = (await snapshots(sessions))[-1]
    assert snapshot.changed is False
    assert snapshot.change_kind is None
    assert snapshot.prev_version_id is None
    assert (snapshot.summary_status, snapshot.summary_reason) == ("none", "listing_unavailable")
    row = await competitor(sessions)
    assert row.listed is False
    assert row.last_changed_at == T0 + timedelta(minutes=15)


async def test_return_with_same_content_is_relisted(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing())
    await poll(sessions, NotFound(), T0 + timedelta(minutes=15))

    recorded = await poll(sessions, listing(seed=7), T0 + timedelta(minutes=30))

    [version] = await versions(sessions)
    snapshot = (await snapshots(sessions))[-1]
    assert recorded.changed is True and recorded.summary_pending is False
    assert (snapshot.change_kind, snapshot.changed_fields) == ("relisted", None)
    assert snapshot.version_id == version.id
    assert snapshot.prev_version_id == version.id
    assert (snapshot.summary_status, snapshot.summary_source) == ("ready", "system")
    assert snapshot.summary == RELISTED_SUMMARY
    row = await competitor(sessions)
    assert row.listed is True
    assert row.current_version_id == version.id
    assert row.last_changed_at == T0 + timedelta(minutes=30)


async def test_return_with_new_content_is_relisted_and_queued(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing())
    await poll(sessions, NotFound(), T0 + timedelta(minutes=15))

    recorded = await poll(sessions, listing(title="Acme Insights"), T0 + timedelta(minutes=30))

    old, new = await versions(sessions)
    snapshot = (await snapshots(sessions))[-1]
    assert recorded.changed is True and recorded.summary_pending is True
    assert snapshot.change_kind == "relisted"
    assert snapshot.changed_fields == [
        {"field": "title", "from": "Acme Analytics", "to": "Acme Insights"}
    ]
    assert (snapshot.version_id, snapshot.prev_version_id) == (new.id, old.id)
    assert (snapshot.summary_status, snapshot.summary_reason) == ("pending", "queued")
    assert snapshot.summary_next_attempt_at is not None
    row = await competitor(sessions)
    assert row.listed is True
    assert row.current_version_id == new.id


async def test_404s_before_any_listing_then_a_listing_is_a_baseline(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    for i in range(3):
        await poll(sessions, NotFound(), T0 + timedelta(minutes=15 * i))
        row = await competitor(sessions)
        assert row.listed is False
        assert row.current_version_id is None

    await poll(sessions, listing(), T0 + timedelta(minutes=45))

    rows = await snapshots(sessions)
    assert [row.summary_reason for row in rows] == ["listing_unavailable"] * 3 + ["first_snapshot"]
    assert not any(row.changed for row in rows)
    row = await competitor(sessions)
    assert row.listed is True
    assert row.last_changed_at is None


async def test_incomplete_listing_is_a_failed_poll(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing())
    before = await competitor(sessions)

    recorded = await poll(sessions, listing(price="   "), T0 + timedelta(minutes=15))

    [version] = await versions(sessions)
    snapshot = (await snapshots(sessions))[-1]
    assert recorded == RecordedPoll(snapshot.id, "incomplete", changed=False, summary_pending=False)
    assert snapshot.outcome == "incomplete"
    assert snapshot.detail == "missing: price"
    assert snapshot.version_id is None
    assert snapshot.prev_version_id is None
    assert (snapshot.summary_status, snapshot.summary_reason) == ("none", "poll_failed")
    row = await competitor(sessions)
    assert (row.listed, row.current_version_id) == (before.listed, before.current_version_id)
    assert version.id == before.current_version_id
    assert row.last_outcome == "incomplete"
    assert row.consecutive_failures == 1


async def test_incomplete_listing_names_missing_fields_in_order(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)

    await poll(sessions, Fetched({"title": "Acme", "description": "Things"}))

    [snapshot] = await snapshots(sessions)
    assert snapshot.detail == "missing: tagline, price"


@pytest.mark.parametrize(
    "result",
    [
        FetchFailed("http_error", "HTTP 503"),
        FetchFailed("timeout", "no response within 10s"),
        FetchFailed("network_error", "ConnectError"),
        FetchFailed("invalid_response", "body is not JSON"),
    ],
)
async def test_failures_are_recorded_with_their_detail(
    sessions: async_sessionmaker[AsyncSession], result: FetchFailed
) -> None:
    await add(sessions)
    await poll(sessions, listing())
    before = await competitor(sessions)

    recorded = await poll(sessions, result, T0 + timedelta(minutes=15))

    snapshot = (await snapshots(sessions))[-1]
    assert recorded == RecordedPoll(snapshot.id, result.outcome, False, False)
    assert (snapshot.outcome, snapshot.detail) == (result.outcome, result.detail)
    assert snapshot.version_id is None
    assert (snapshot.summary_status, snapshot.summary_reason) == ("none", "poll_failed")
    row = await competitor(sessions)
    assert (row.listed, row.current_version_id) == (True, before.current_version_id)
    assert row.last_outcome == result.outcome
    assert row.last_polled_at == T0 + timedelta(minutes=15)


async def set_next_poll_at(sessions: async_sessionmaker[AsyncSession], value: datetime) -> None:
    async with sessions.begin() as session:
        (await session.get_one(Competitor, "acme")).next_poll_at = value


async def failure_delays(
    sessions: async_sessionmaker[AsyncSession], interval: float, failures: int
) -> list[float]:
    """Seconds from each failed poll to the next poll, after a claim set the full interval."""
    delays = []
    fetched_at = T0
    for _ in range(failures):
        await set_next_poll_at(sessions, fetched_at + timedelta(seconds=interval))
        await poll(sessions, FetchFailed("http_error", "HTTP 500"), fetched_at, interval=interval)
        next_poll_at = (await competitor(sessions)).next_poll_at
        delays.append((next_poll_at - fetched_at).total_seconds())
        fetched_at = next_poll_at
    return delays


async def test_failures_pull_the_next_poll_earlier_with_backoff(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)

    assert await failure_delays(sessions, 900, 6) == [30, 60, 120, 240, 480, 900]
    assert (await competitor(sessions)).consecutive_failures == 6

    # The retry never pushes the poll later than the time the claim already set.
    await set_next_poll_at(sessions, T0 + timedelta(seconds=10))
    await poll(sessions, FetchFailed("timeout", "no response within 10s"), T0)
    assert (await competitor(sessions)).next_poll_at == T0 + timedelta(seconds=10)


async def test_backoff_is_capped_at_the_interval(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)

    assert await failure_delays(sessions, 45, 3) == [30, 45, 45]


async def test_long_failure_streak_does_not_overflow(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    async with sessions.begin() as session:
        (await session.get_one(Competitor, "acme")).consecutive_failures = 5000

    await set_next_poll_at(sessions, T0 + timedelta(seconds=INTERVAL))
    await poll(sessions, FetchFailed("http_error", "HTTP 500"))

    row = await competitor(sessions)
    assert row.consecutive_failures == 5001
    assert row.next_poll_at == T0 + timedelta(seconds=INTERVAL)


async def test_success_resets_the_failure_count(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, FetchFailed("http_error", "HTTP 500"))
    await poll(sessions, listing(price="   "), T0 + timedelta(minutes=1))
    assert (await competitor(sessions)).consecutive_failures == 2

    await set_next_poll_at(sessions, T0 + timedelta(minutes=17))
    await poll(sessions, listing(), T0 + timedelta(minutes=2))

    row = await competitor(sessions)
    assert row.consecutive_failures == 0
    assert row.next_poll_at == T0 + timedelta(minutes=17)


async def test_not_found_does_not_count_as_a_failure(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, FetchFailed("http_error", "HTTP 500"))

    await set_next_poll_at(sessions, T0 + timedelta(minutes=16))
    await poll(sessions, NotFound(), T0 + timedelta(minutes=1))
    await poll(sessions, NotFound(), T0 + timedelta(minutes=2))

    row = await competitor(sessions)
    assert row.consecutive_failures == 0
    assert row.next_poll_at == T0 + timedelta(minutes=16)


async def test_removed_competitor_gets_no_snapshot(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    await poll(sessions, listing())
    async with sessions.begin() as session:
        (await session.get_one(Competitor, "acme")).removed_at = T0

    for result in (listing(price="$29/mo"), NotFound(), FetchFailed("timeout", "x")):
        recorded = await record_poll(
            sessions,
            "acme",
            result,
            T0 + timedelta(minutes=15),
            interval_seconds=INTERVAL,
            retry_base_seconds=RETRY_BASE,
        )
        assert recorded is None

    assert await snapshot_count(sessions) == 1
    assert len(await versions(sessions)) == 1
    row = await competitor(sessions)
    assert (row.last_polled_at, row.consecutive_failures) == (T0, 0)


async def test_unknown_competitor_gets_no_snapshot(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    recorded = await record_poll(
        sessions,
        "nobody",
        listing(),
        T0,
        interval_seconds=INTERVAL,
        retry_base_seconds=RETRY_BASE,
    )

    assert recorded is None
    assert await snapshot_count(sessions) == 0
    assert await versions(sessions) == []


async def test_field_holding_an_object_is_incomplete_not_a_crash(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await add(sessions)
    payload = dict(listing().payload)
    payload["price"] = {"amount": 29, "currency": "USD"}
    payload["title"] = ["Acme"]

    recorded = await poll(sessions, Fetched(payload))

    [snapshot] = await snapshots(sessions)
    assert recorded.outcome == "incomplete"
    assert snapshot.detail == "missing: title, price"
    assert await versions(sessions) == []
    assert (await competitor(sessions)).listed is None


async def test_unparsed_price_is_recorded_and_logged(
    sessions: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    await add(sessions)

    with caplog.at_level(logging.WARNING, logger="competitorpulse.polling.record"):
        recorded = await poll(sessions, listing(price="Contact sales"))

    [version] = await versions(sessions)
    assert recorded.outcome == "ok"
    assert version.price_display == "Contact sales"
    assert version.price_amount is None
    [message] = [r.getMessage() for r in caplog.records if r.name.endswith("polling.record")]
    assert "acme" in message
    assert "Contact sales" in message
