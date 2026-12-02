# One image for the api, the worker and the migrate job; compose picks the command.

FROM python:3.14-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /bin/uv

# The interpreter of this image is reused as-is by the final stage, which has the same path.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Dependencies first, in their own layer, so source edits do not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-editable

COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable


FROM python:3.14-slim

RUN groupadd --system --gid 999 app \
    && useradd --system --gid 999 --uid 999 --no-create-home app

WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
# Alembic reads its configuration from pyproject.toml and its scripts from migrations/.
COPY --chown=app:app pyproject.toml /app/pyproject.toml
COPY --chown=app:app migrations /app/migrations

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8000
CMD ["uvicorn", "competitorpulse.api.app:create_app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8000"]
