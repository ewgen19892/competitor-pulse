"""The `api` process: a FastAPI app. Routes read their dependencies from app.state."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import Lifespan

from competitorpulse.api.routes import router
from competitorpulse.config import Settings
from competitorpulse.db.engine import create_engine, create_sessionmaker


def _build_app(lifespan: Lifespan[FastAPI] | None = None) -> FastAPI:
    app = FastAPI(title="CompetitorPulse API", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    return app


def create_app(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> FastAPI:
    app = _build_app()
    app.state.sessions = sessions
    app.state.settings = settings
    return app


def create_app_from_env() -> FastAPI:
    """The uvicorn `--factory` target; the engine lives as long as the app's lifespan."""
    settings = Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url)
        app.state.sessions = create_sessionmaker(engine)
        try:
            yield
        finally:
            await engine.dispose()

    app = _build_app(lifespan)
    app.state.settings = settings
    return app


def openapi_schema() -> dict[str, Any]:
    """The schema alone; building it touches neither the database nor the environment."""
    return _build_app().openapi()
