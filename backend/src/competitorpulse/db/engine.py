from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(database_url: str) -> AsyncEngine:
    # Pre-ping replaces connections a database restart left stale instead of failing a request
    # on each; the connect timeout keeps a host that never answers from hanging the caller.
    return create_async_engine(
        database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # Rows stay readable after commit, so callers can hand them to the API layer without reloading.
    return async_sessionmaker(engine, expire_on_commit=False)
