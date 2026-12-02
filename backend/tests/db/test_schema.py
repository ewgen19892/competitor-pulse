from datetime import UTC, datetime
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from competitorpulse.db.models import Base, Competitor, ListingVersion, Snapshot
from competitorpulse.types import FRONT_OF_QUEUE

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def make_version(competitor_id: str, content_hash: str = "h1") -> ListingVersion:
    return ListingVersion(
        competitor_id=competitor_id,
        content_hash=content_hash,
        first_seen_at=NOW,
        title="Acme",
        tagline="Fast",
        description="Does things",
        price_display="$29/mo",
        price_key="29.00 USD month",
    )


async def test_models_match_the_migration(engine: AsyncEngine) -> None:
    def diff(conn: Connection) -> list[Any]:
        context = MigrationContext.configure(
            conn, opts={"compare_type": True, "compare_server_default": True}
        )
        return compare_metadata(context, Base.metadata)

    async with engine.connect() as conn:
        assert await conn.run_sync(diff) == []


async def test_outcome_check_rejects_unknown_value(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        session.add(Competitor(id="a"))
        await session.flush()
        session.add(Snapshot(competitor_id="a", fetched_at=NOW, outcome="weird"))
        with pytest.raises(IntegrityError, match="ck_snapshots_outcome"):
            await session.flush()


async def test_version_hash_is_unique_per_competitor(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        session.add_all([Competitor(id="a"), Competitor(id="b")])
        await session.flush()
        session.add_all([make_version("a"), make_version("b")])
        await session.flush()
        session.add(make_version("a"))
        with pytest.raises(IntegrityError, match="uq_listing_versions_competitor_id_content_hash"):
            await session.flush()


async def test_new_competitor_is_due_at_the_front_of_the_queue(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        competitor = Competitor(id="a")
        session.add(competitor)
        await session.flush()
        await session.refresh(competitor)

        assert competitor.next_poll_at == FRONT_OF_QUEUE
        assert competitor.consecutive_failures == 0
        assert competitor.removed_at is None


async def test_deleting_a_competitor_row_cascades(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        competitor = Competitor(id="a")
        session.add_all([competitor, Competitor(id="b")])
        await session.flush()
        version = make_version("a")
        session.add_all([version, make_version("b")])
        await session.flush()
        # The competitor points back at its own version, as a real poll leaves it.
        competitor.current_version_id = version.id
        session.add_all(
            [
                Snapshot(competitor_id="a", fetched_at=NOW, outcome="ok", version_id=version.id),
                Snapshot(competitor_id="b", fetched_at=NOW, outcome="timeout"),
            ]
        )
        await session.commit()

    async with sessions() as session:
        await session.execute(delete(Competitor).where(Competitor.id == "a"))
        await session.commit()

        versions = await session.scalars(select(ListingVersion.competitor_id))
        snapshots = await session.scalars(select(Snapshot.competitor_id))
        assert list(versions) == ["b"]
        assert list(snapshots) == ["b"]
        assert await session.scalar(select(func.count()).select_from(Competitor)) == 1
