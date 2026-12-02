from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from competitorpulse.api.app import create_app
from competitorpulse.config import Settings
from competitorpulse.db.engine import create_sessionmaker
from competitorpulse.db.models import Competitor, ListingVersion, Snapshot

SNAPSHOT_KEYS = {
    "id",
    "fetchedAt",
    "outcome",
    "detail",
    "title",
    "tagline",
    "price",
    "description",
    "changed",
    "changeKind",
    "changedFields",
    "summary",
    "summaryStatus",
    "summarySource",
    "summaryReason",
    "summaryDetail",
    "summaryAttempts",
}
BASE = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def version(competitor_id: str, price: str, content_hash: str) -> ListingVersion:
    return ListingVersion(
        competitor_id=competitor_id,
        content_hash=content_hash,
        first_seen_at=BASE,
        title="Acme CRM",
        tagline="Simple CRM for small teams",
        description="Track leads and deals in one place.",
        price_display=price,
        price_key=price,
    )


async def add_competitor(sessions: async_sessionmaker[AsyncSession], competitor_id: str) -> None:
    async with sessions.begin() as session:
        session.add(Competitor(id=competitor_id))


async def add_ok_snapshots(
    sessions: async_sessionmaker[AsyncSession], competitor_id: str, count: int
) -> None:
    async with sessions.begin() as session:
        listing = version(competitor_id, "$29/mo", "h1")
        session.add(listing)
        await session.flush()
        session.add_all(
            Snapshot(
                competitor_id=competitor_id,
                fetched_at=BASE + timedelta(minutes=15 * i),
                outcome="ok",
                version_id=listing.id,
                summary_reason="no_change",
            )
            for i in range(count)
        )


async def snapshots(
    client: AsyncClient, competitor_id: str, **params: int
) -> list[dict[str, object]]:
    response = await client.get(f"/api/competitors/{competitor_id}/snapshots", params=params)
    assert response.status_code == 200
    body: list[dict[str, object]] = response.json()
    return body


async def test_snapshots_are_newest_first_with_the_contract_fields(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    await add_ok_snapshots(sessions, "acme", 3)

    items = await snapshots(client, "acme")

    assert len(items) == 3
    for item in items:
        assert set(item) == SNAPSHOT_KEYS
        assert str(item["fetchedAt"]).endswith("Z")
    ids = [int(str(item["id"])) for item in items]
    assert ids == sorted(ids, reverse=True)
    assert len(set(ids)) == 3
    assert items[0]["fetchedAt"] == "2026-12-01T12:30:00Z"
    newest = items[0]
    assert newest["title"] == "Acme CRM"
    assert newest["tagline"] == "Simple CRM for small teams"
    assert newest["price"] == "$29/mo"
    assert newest["description"] == "Track leads and deals in one place."
    assert newest["changed"] is False
    assert newest["summary"] is None
    assert newest["summaryStatus"] == "none"
    assert newest["summaryReason"] == "no_change"
    assert newest["summaryAttempts"] == 0


async def test_failed_poll_has_null_listing_fields(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    await add_ok_snapshots(sessions, "acme", 1)
    async with sessions.begin() as session:
        session.add(
            Snapshot(
                competitor_id="acme",
                fetched_at=BASE + timedelta(hours=1),
                outcome="http_error",
                detail="HTTP 500",
                summary_reason="poll_failed",
            )
        )

    failed, ok = await snapshots(client, "acme")

    assert failed["outcome"] == "http_error"
    assert failed["detail"] == "HTTP 500"
    assert failed["title"] is None
    assert failed["tagline"] is None
    assert failed["price"] is None
    assert failed["description"] is None
    assert failed["summaryReason"] == "poll_failed"
    assert ok["title"] == "Acme CRM"


async def test_changed_snapshot_carries_changed_fields(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    async with sessions.begin() as session:
        before, after = version("acme", "$39/mo", "h1"), version("acme", "$29/mo", "h2")
        session.add_all([before, after])
        await session.flush()
        session.add(
            Snapshot(
                competitor_id="acme",
                fetched_at=BASE,
                outcome="ok",
                version_id=after.id,
                prev_version_id=before.id,
                changed=True,
                change_kind="content",
                changed_fields=[{"field": "price", "from": "$39/mo", "to": "$29/mo"}],
                summary="Price dropped from $39/mo to $29/mo.",
                summary_status="ready",
                summary_source="llm",
                summary_attempts=1,
            )
        )

    [item] = await snapshots(client, "acme")

    assert item["changed"] is True
    assert item["changeKind"] == "content"
    assert item["changedFields"] == [{"field": "price", "from": "$39/mo", "to": "$29/mo"}]
    assert item["price"] == "$29/mo"
    assert item["summary"] == "Price dropped from $39/mo to $29/mo."
    assert item["summaryStatus"] == "ready"
    assert item["summarySource"] == "llm"
    assert item["summaryAttempts"] == 1


async def test_default_returns_the_whole_history(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    await add_ok_snapshots(sessions, "acme", 150)

    assert len(await snapshots(client, "acme")) == 150


async def test_limit_and_before_page_backwards(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    await add_ok_snapshots(sessions, "acme", 150)
    everything = [item["id"] for item in await snapshots(client, "acme")]

    first = await snapshots(client, "acme", limit=100)
    rest = await snapshots(client, "acme", limit=100, before=int(str(first[-1]["id"])))

    assert [item["id"] for item in first] == everything[:100]
    assert [item["id"] for item in rest] == everything[100:]
    assert len(rest) == 50


async def test_snapshots_of_other_competitors_are_not_shown(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await add_competitor(sessions, "acme")
    await add_competitor(sessions, "other")
    await add_ok_snapshots(sessions, "other", 2)

    assert await snapshots(client, "acme") == []


@pytest.mark.parametrize("limit", [0, -1, 10001, "x"])
async def test_bad_limit_is_422(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession], limit: int | str
) -> None:
    await add_competitor(sessions, "acme")

    response = await client.get("/api/competitors/acme/snapshots", params={"limit": limit})

    assert response.status_code == 422
    assert "detail" in response.json()


@pytest.mark.parametrize("before", [0, -5, "x", 2**63, 10**30])
async def test_bad_before_is_422(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession], before: int | str
) -> None:
    await add_competitor(sessions, "acme")

    response = await client.get("/api/competitors/acme/snapshots", params={"before": before})

    assert response.status_code == 422


async def test_unknown_or_removed_competitor_is_404(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    assert (await client.get("/api/competitors/nobody/snapshots")).status_code == 404

    async with sessions.begin() as session:
        session.add(Competitor(id="acme", removed_at=BASE))
    response = await client.get("/api/competitors/acme/snapshots")

    assert response.status_code == 404
    assert "detail" in response.json()


async def test_timestamps_are_utc_whatever_the_session_time_zone(
    database_url: str, sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await add_competitor(sessions, "acme")
    await add_ok_snapshots(sessions, "acme", 1)
    tokyo = create_async_engine(database_url, connect_args={"options": "-c timezone=Asia/Tokyo"})
    app = create_app(create_sessionmaker(tokyo), settings)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            [item] = await snapshots(client, "acme")
    finally:
        await tokyo.dispose()

    assert item["fetchedAt"] == "2026-12-01T12:00:00Z"
