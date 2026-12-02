"""Alembic environment: migrates the database named by DATABASE_URL, synchronously via psycopg."""

import os

from alembic import context
from sqlalchemy import create_engine, pool

from competitorpulse.db.models import Base

target_metadata = Base.metadata
database_url = os.environ["DATABASE_URL"]


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
