import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from competitorpulse.api.schemas import competitor_status
from competitorpulse.db.models import Competitor, Snapshot
from competitorpulse.polling.record import record_poll
from competitorpulse.source.client import FetchFailed, NotFound
from competitorpulse.types import FRONT_OF_QUEUE

COMPETITOR_KEYS = {"id", "createdAt", "status", "lastPolledAt", "lastChangedAt", "changedLast24h"}


async def get_row(sessions: async_sessionmaker[AsyncSession], competitor_id: str) -> Competitor:
    async with sessions() as session:
        return await session.get_one(Competitor, competitor_id)


async def listed_ids(client: AsyncClient) -> list[str]:
    response = await client.get("/api/competitors")
    assert response.status_code == 200
    return [item["id"] for item in response.json()]


async def test_add_returns_201_and_the_competitor(client: AsyncClient) -> None:
    response = await client.post("/api/competitors", json={"id": "acme-crm"})

    assert response.status_code == 201
    body = response.json()
    assert set(body) == COMPETITOR_KEYS
    assert body["id"] == "acme-crm"
    assert body["status"] == "pending"
    assert body["changedLast24h"] is False
    assert body["lastPolledAt"] is None
    assert body["lastChangedAt"] is None
    assert body["createdAt"].endswith("Z")


async def test_added_competitor_is_at_the_front_of_the_queue(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/api/competitors", json={"id": "acme-crm"})

    row = await get_row(sessions, "acme-crm")
    assert row.next_poll_at == FRONT_OF_QUEUE
    assert row.removed_at is None


async def test_id_is_trimmed_and_case_is_kept(client: AsyncClient) -> None:
    response = await client.post("/api/competitors", json={"id": " Acme-CRM "})

    assert response.status_code == 201
    assert response.json()["id"] == "Acme-CRM"
    assert await listed_ids(client) == ["Acme-CRM"]


@pytest.mark.parametrize("bad", ["", "   ", "a b", "-abc", "a/b", "../x", "a%2Fb", "x" * 65, "ünï"])
async def test_invalid_id_is_422(client: AsyncClient, bad: str) -> None:
    response = await client.post("/api/competitors", json={"id": bad})

    assert response.status_code == 422
    assert "detail" in response.json()
    assert await listed_ids(client) == []


@pytest.mark.parametrize("body", [{}, {"id": 5}, {"id": None}, []])
async def test_malformed_body_is_422(client: AsyncClient, body: Any) -> None:
    response = await client.post("/api/competitors", json=body)

    assert response.status_code == 422
    assert "detail" in response.json()
    assert await listed_ids(client) == []


async def test_longest_valid_id_is_accepted(client: AsyncClient) -> None:
    response = await client.post("/api/competitors", json={"id": "x" * 64})

    assert response.status_code == 201


async def test_duplicate_is_409(client: AsyncClient) -> None:
    assert (await client.post("/api/competitors", json={"id": "acme"})).status_code == 201

    response = await client.post("/api/competitors", json={"id": "acme"})

    assert response.status_code == 409
    assert "detail" in response.json()
    assert await listed_ids(client) == ["acme"]


async def test_simultaneous_duplicates_give_201_and_409(client: AsyncClient) -> None:
    responses = await asyncio.gather(
        client.post("/api/competitors", json={"id": "acme"}),
        client.post("/api/competitors", json={"id": "acme"}),
    )

    assert sorted(r.status_code for r in responses) == [201, 409]
    assert await listed_ids(client) == ["acme"]


async def test_simultaneous_restores_give_201_and_409(client: AsyncClient) -> None:
    await client.post("/api/competitors", json={"id": "acme"})
    await client.delete("/api/competitors/acme")

    responses = await asyncio.gather(
        client.post("/api/competitors", json={"id": "acme"}),
        client.post("/api/competitors", json={"id": "acme"}),
    )

    assert sorted(r.status_code for r in responses) == [201, 409]


async def test_list_is_ordered_by_creation_and_has_the_contract_field(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    base = datetime(2026, 12, 1, tzinfo=UTC)
    async with sessions.begin() as session:
        session.add_all(
            [
                Competitor(id="zeta", created_at=base),
                Competitor(id="alpha", created_at=base + timedelta(minutes=2)),
                Competitor(id="mid", created_at=base + timedelta(minutes=1)),
            ]
        )

    response = await client.get("/api/competitors")

    assert response.status_code == 200
    items = response.json()
    assert [item["id"] for item in items] == ["zeta", "mid", "alpha"]
    for item in items:
        assert isinstance(item["id"], str)
        assert set(item) == COMPETITOR_KEYS
    assert items[0]["createdAt"] == "2026-12-01T00:00:00Z"


async def test_delete_is_204_and_hides_the_competitor(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/api/competitors", json={"id": "acme"})
    await client.post("/api/competitors", json={"id": "other"})

    response = await client.delete("/api/competitors/acme")

    assert response.status_code == 204
    assert response.content == b""
    assert await listed_ids(client) == ["other"]
    row = await get_row(sessions, "acme")
    assert row.removed_at is not None


async def test_delete_unknown_or_removed_is_404(client: AsyncClient) -> None:
    assert (await client.delete("/api/competitors/nobody")).status_code == 404

    await client.post("/api/competitors", json={"id": "acme"})
    assert (await client.delete("/api/competitors/acme")).status_code == 204
    response = await client.delete("/api/competitors/acme")

    assert response.status_code == 404
    assert "detail" in response.json()


async def test_adding_a_removed_id_restores_it_with_history(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/api/competitors", json={"id": "acme"})
    async with sessions.begin() as session:
        session.add(
            Snapshot(
                competitor_id="acme",
                fetched_at=func.now(),
                outcome="timeout",
                detail="no answer in 10 s",
                summary_reason="poll_failed",
            )
        )
        competitor = await session.get_one(Competitor, "acme")
        competitor.next_poll_at = datetime(2030, 1, 1, tzinfo=UTC)
        competitor.last_outcome = "timeout"
        competitor.consecutive_failures = 1
    created_at = (await get_row(sessions, "acme")).created_at
    await client.delete("/api/competitors/acme")

    response = await client.post("/api/competitors", json={"id": "acme"})

    assert response.status_code == 201
    assert response.json()["id"] == "acme"
    row = await get_row(sessions, "acme")
    assert row.removed_at is None
    assert row.next_poll_at == FRONT_OF_QUEUE
    assert row.created_at == created_at
    assert row.last_outcome == "timeout"
    assert row.consecutive_failures == 1
    snapshots = await client.get("/api/competitors/acme/snapshots")
    assert snapshots.status_code == 200
    assert [s["outcome"] for s in snapshots.json()] == ["timeout"]
    assert await listed_ids(client) == ["acme"]


@pytest.mark.parametrize(
    ("listed", "has_listing", "failures", "status"),
    [
        (None, False, 0, "pending"),
        (None, False, 2, "pending"),
        (None, False, 3, "failing"),
        (False, False, 0, "not_found"),
        (False, False, 5, "not_found"),
        (True, True, 0, "active"),
        (True, True, 2, "active"),
        (True, True, 3, "failing"),
        (False, True, 0, "delisted"),
        (False, True, 5, "delisted"),
    ],
)
def test_competitor_status(
    listed: bool | None, has_listing: bool, failures: int, status: str
) -> None:
    assert competitor_status(listed, has_listing, failures) == status


async def record(
    sessions: async_sessionmaker[AsyncSession], result: NotFound | FetchFailed, minutes: int
) -> None:
    fetched_at = datetime(2026, 12, 2, 12, 0, tzinfo=UTC) + timedelta(minutes=minutes)
    await record_poll(
        sessions, "acme", result, fetched_at, interval_seconds=900, retry_base_seconds=30
    )


async def status_of(client: AsyncClient) -> str:
    [item] = (await client.get("/api/competitors")).json()
    return str(item["status"])


async def test_not_found_survives_a_failed_poll(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/api/competitors", json={"id": "acme"})
    await record(sessions, NotFound(), 0)

    await record(sessions, FetchFailed("http_error", "HTTP 503"), 1)

    assert await status_of(client) == "not_found"


async def test_never_answered_is_failing_after_three_failed_polls(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/api/competitors", json={"id": "acme"})
    for minute in range(3):
        await record(sessions, FetchFailed("timeout", "no response within 10s"), minute)

    assert await status_of(client) == "failing"


async def test_status_is_derived_in_the_list(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions.begin() as session:
        session.add(
            Competitor(id="typo", listed=False, last_outcome="not_found", last_polled_at=func.now())
        )

    [item] = (await client.get("/api/competitors")).json()

    assert item["status"] == "not_found"
    assert item["lastPolledAt"].endswith("Z")


async def test_changed_last_24h_boundary(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        session.add_all(
            [
                Competitor(id="recent", last_changed_at=now - timedelta(hours=23)),
                Competitor(id="old", last_changed_at=now - timedelta(hours=25)),
                Competitor(id="never", last_changed_at=None),
            ]
        )

    items = (await client.get("/api/competitors")).json()

    flags = {item["id"]: item["changedLast24h"] for item in items}
    assert flags == {"recent": True, "old": False, "never": False}
    changed_at = {item["id"]: item["lastChangedAt"] for item in items}
    assert changed_at["never"] is None
    assert changed_at["recent"].endswith("Z")


# Ids that the pattern rejects can never be tracked; they must not reach the database either.
@pytest.mark.parametrize("path_id", ["a%00b", "-abc", "a%20b", "abc%0A", "x" * 65, "%C3%BCn"])
@pytest.mark.parametrize(
    ("method", "suffix"), [("DELETE", ""), ("GET", "/snapshots")], ids=["delete", "snapshots"]
)
async def test_never_valid_path_id_is_404(
    client: AsyncClient, method: str, suffix: str, path_id: str
) -> None:
    response = await client.request(method, f"/api/competitors/{path_id}{suffix}")

    assert response.status_code == 404
    assert "detail" in response.json()
