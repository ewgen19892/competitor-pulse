from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from competitorpulse.api.app import create_app, create_app_from_env
from competitorpulse.config import Settings
from competitorpulse.db.engine import create_sessionmaker
from competitorpulse.db.models import Competitor, LlmUsage
from competitorpulse.types import FRONT_OF_QUEUE


async def db_today(sessions: async_sessionmaker[AsyncSession]) -> date:
    async with sessions() as session:
        now = await session.scalar(select(func.now()))
    assert now is not None
    return now.astimezone(UTC).date()


async def test_status_reports_schedule_and_budget(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    today = await db_today(sessions)
    async with sessions.begin() as session:
        session.add_all(
            [
                Competitor(id="late", next_poll_at=now - timedelta(seconds=600)),
                Competitor(id="due-later", next_poll_at=now + timedelta(seconds=600)),
                Competitor(id="removed", next_poll_at=now - timedelta(hours=5), removed_at=now),
                LlmUsage(day=today, calls=7),
                LlmUsage(day=today - timedelta(days=1), calls=1999),
            ]
        )

    response = await client.get("/api/status")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "pollIntervalSeconds",
        "tracked",
        "overdue",
        "oldestOverdueSeconds",
        "llm",
    }
    assert body["pollIntervalSeconds"] == 900
    assert body["tracked"] == 2
    assert body["overdue"] == 1
    assert body["oldestOverdueSeconds"] == pytest.approx(600, abs=30)
    assert body["llm"] == {"day": today.isoformat(), "used": 7, "cap": 2000}


async def test_never_polled_competitors_do_not_distort_the_lag(
    client: AsyncClient, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions.begin() as session:
        session.add_all(
            [
                Competitor(id="new", next_poll_at=FRONT_OF_QUEUE),
                Competitor(id="later", next_poll_at=datetime.now(UTC) + timedelta(minutes=5)),
            ]
        )

    body = (await client.get("/api/status")).json()

    assert body["tracked"] == 2
    assert body["overdue"] == 1
    assert body["oldestOverdueSeconds"] is None
    assert body["llm"]["used"] == 0


async def test_nothing_tracked(client: AsyncClient) -> None:
    body = (await client.get("/api/status")).json()

    assert body["tracked"] == 0
    assert body["overdue"] == 0
    assert body["oldestOverdueSeconds"] is None


async def test_health(client: AsyncClient) -> None:
    response = await client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_is_503_without_a_database(settings: Settings) -> None:
    # Nothing listens on port 1, so the connection is refused at once.
    engine = create_async_engine("postgresql+psycopg://user:password@127.0.0.1:1/none")
    app = create_app(create_sessionmaker(engine), settings)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/health")
    finally:
        await engine.dispose()

    assert response.status_code == 503
    assert "detail" in response.json()


async def test_app_from_env_opens_its_engine_in_the_lifespan(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    app = create_app_from_env()

    # ASGITransport skips the lifespan, so it is entered by hand.
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/api/health")

    assert response.status_code == 200
