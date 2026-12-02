.PHONY: up down migrate test lint e2e openapi

WEB_PORT ?= 3000
API_PORT ?= 8000
LISTING_SOURCE_PORT ?= 4002
MOCK_LLM_PORT ?= 4001

# The smoke test runs in a project of its own on a fresh database: summaries are reused when a
# competitor repeats a transition, so history from an earlier run would hide the LLM calls it
# checks for. It uses the same host ports, so stop the main stack first (make down).
E2E_COMPOSE := docker compose --project-name competitorpulse-e2e

up:
	docker compose up --build -d

down:
	docker compose down

migrate:
	docker compose run --rm migrate

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy
	cd frontend && npm run typecheck && npm run lint

test:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
	cd frontend && npm run typecheck && npm run lint && npm test && npm run build

e2e:
	$(E2E_COMPOSE) down --volumes --remove-orphans
	POLL_INTERVAL_SECONDS=5 $(E2E_COMPOSE) up --build -d
	@status=0; \
	API_URL=http://localhost:$(API_PORT) SOURCE_URL=http://localhost:$(LISTING_SOURCE_PORT) \
	LLM_URL=http://localhost:$(MOCK_LLM_PORT) WEB_URL=http://localhost:$(WEB_PORT) \
		python3 scripts/e2e_smoke.py || status=$$?; \
	if [ $$status -ne 0 ]; then $(E2E_COMPOSE) logs --tail=100 api worker; fi; \
	$(E2E_COMPOSE) down --volumes; \
	echo "e2e: smoke test exited with $$status"; \
	exit $$status

openapi:
	cd backend && uv run python -m competitorpulse.api.export_openapi > openapi.json
	cd frontend && npm run gen:api
