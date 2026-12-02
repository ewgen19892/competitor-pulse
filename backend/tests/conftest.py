from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from testcontainers.community.postgres import PostgresContainer

from competitorpulse.db.engine import create_engine, create_sessionmaker

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:18", driver="psycopg") as postgres:
        url = postgres.get_connection_url()
        # The Alembic environment reads the URL from the environment, as it does in production.
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("DATABASE_URL", url)
            command.upgrade(Config(toml_file=PYPROJECT), "head")
        yield url


@pytest.fixture(scope="session")
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE competitors, listing_versions, snapshots, llm_usage "
                "RESTART IDENTITY CASCADE"
            )
        )
    return create_sessionmaker(engine)
