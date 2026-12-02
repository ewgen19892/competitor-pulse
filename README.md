# CompetitorPulse

CompetitorPulse tracks competitor product listings: a worker polls an unreliable listing source
within its rate limit, decides whether each poll changed something a product manager cares about,
and has an LLM summarise that change under a hard daily call cap. Every poll is kept, whether it
was unchanged, changed or failed, and a small React UI shows each competitor's history as a
timeline, newest first. The backend is Python 3.14 (FastAPI, SQLAlchemy, PostgreSQL 18 with
Alembic migrations), and the whole system starts with `docker compose up`.

## Run it

Docker Engine with Compose v2 is the only requirement; every setting has a default.

```bash
docker compose up                # add -d to run in the background
```

| What | URL |
| --- | --- |
| UI | http://localhost:3000 |
| API (and its OpenAPI docs at `/docs`) | http://localhost:8000 |
| Listing source (the provided one, unmodified) | http://localhost:4002 |
| Mock LLM (the provided one, unmodified) | http://localhost:4001 |

Services: `db` (PostgreSQL 18), `migrate`, `api`, `worker`, `web` (nginx), `listing-source` and
`mock-llm`. `migrate` runs `alembic upgrade head` by itself before `api` and `worker` start; to
run it alone:

```bash
docker compose run --rm migrate          # same as: make migrate
```

Ports in use? Move them, then use the moved ports in the commands below:

```bash
WEB_PORT=13000 API_PORT=18000 LISTING_SOURCE_PORT=14002 MOCK_LLM_PORT=14001 docker compose up -d
```

`docker compose down` keeps the database; `docker compose down -v` deletes it.

## Try it

Start from a fresh database (`docker compose down -v` first if the stack was used before): a
transition that already has a summary reuses it, with no LLM call. Reset the source and stop its
automatic listing changes:

```bash
curl -X POST localhost:4002/control/reset
curl -X POST localhost:4002/control/configure -d '{"versionIntervalSeconds": 0}'
```

Track three competitors:

```bash
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "acme-crm"}'
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "ferry-pay"}'
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "zzz-typo"}'
```

`zzz-typo` shows `not found`; the others get a first snapshot, then "No change since the previous
snapshot." although the raw response differs. Watch the timelines in the UI
(http://localhost:3000/competitors/acme-crm, and `ferry-pay` for the third row). Each step shows up
on the next poll, within about 30 seconds; run the rows in order and wait for each to appear before
running the next:

| To see | Run | What appears |
| --- | --- | --- |
| A change and its summary | `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 2}'` | `price: $39/mo → $29/mo` and the mock's summary. |
| An LLM failure, retried | `curl -X POST localhost:4001/control/configure -d '{"failNext": 1}'` then `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 1}'` | "The LLM call failed (HTTP 500); retrying.", then the summary. |
| A listing disappearing | `curl -X POST localhost:4002/control/advance -d '{"id": "ferry-pay", "steps": 2}'` | "Delisted", no LLM call. |
| The daily cap | `LLM_DAILY_CALL_CAP=0 docker compose up -d`, then `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 2}'` | "Daily LLM budget is used up; the summary will be generated after 00:00 UTC." A plain `docker compose up -d` restores the cap; the deferred summary still waits for 00:00 UTC. |

`curl -X POST localhost:4002/control/reset` and `curl -X POST localhost:4001/control/reset` put
both helpers back to their defaults.

## API and what the user sees

The assignment's four endpoints keep its shapes and status codes; `backend/openapi.json` (also at
`/docs`) is the full schema. Additions: `GET /api/status`, `GET /api/health` and extra competitor
and snapshot fields. Listing fields are `null` unless `outcome` is `ok`.
Snapshots come newest first, the whole history by default up to 10,000 rows (90 days at the
production interval is about 8,600); `limit` and `before` page backwards.

**Why there is no summary.** `summaryReason` is a machine code; the UI turns it into a sentence:

| `summaryStatus` | `summaryReason` | The UI shows |
| --- | --- | --- |
| `none` | `no_change` | No change since the previous snapshot. |
| `none` | `first_snapshot` | First snapshot — nothing to compare with yet. |
| `none` | `poll_failed` | The poll failed: *detail*. |
| `none` | `listing_unavailable` | The source has no listing for this id (404). |
| `pending` | `queued` | Summary is being generated. |
| `pending` | `retry_scheduled` | The LLM call failed (*detail*); retrying. |
| `pending` | `daily_cap_reached` | Daily LLM budget is used up; the summary will be generated after 00:00 UTC. |
| `failed` | `llm_timeout` | No summary: the LLM timed out after *N* attempts. |
| `failed` | `llm_error` | No summary: the LLM failed after *N* attempts. |
| `failed` | `llm_unusable_output` | No summary: the LLM returned an unusable answer after *N* attempts. |
| `failed` | `expired` | No summary: the change was not summarised in time. |

A `ready` summary is shown as it is: written by the LLM, reused from the same earlier transition,
or one of two fixed sentences for a listing that disappeared or came back.

## Configuration

Compose passes these from your shell or a `.env` file; the application itself never reads `.env`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOURCE_BASE_URL` | `http://listing-source:4002` | `GET {base}/listings/{id}` is called. |
| `POLL_INTERVAL_SECONDS` | `30` in Compose, `900` in code | No more often than this (a failed poll is retried sooner); later when capacity is short. |
| `SOURCE_MAX_RPS` | `5` | Request rate ceiling. |
| `SOURCE_TIMEOUT_SECONDS` | `10` | Per request. |
| `POLL_MAX_CONCURRENCY` | `50` | Requests in flight. |
| `POLL_RETRY_BASE_SECONDS` | `30` | Retry delay after a failed poll, doubling. |
| `LLM_BASE_URL` | `http://mock-llm:4001/v1` | `{base}/chat/completions` is called. |
| `LLM_API_KEY` | `mock-key` | Bearer key. |
| `LLM_MODEL` | `mock-llm` | |
| `LLM_TIMEOUT_SECONDS` | `15` | Per call. |
| `LLM_MAX_ATTEMPTS` | `3` | Per summary. |
| `LLM_DAILY_CALL_CAP` | `2000` | Per UTC day; `0` makes no calls. |
| `LLM_MAX_CONCURRENCY` | `4` | Calls in flight. |
| `SUMMARY_MAX_AGE_HOURS` | `24` | Then a pending summary expires. |
| `LOG_LEVEL` | `INFO` | |
| `DATABASE_URL` | built by Compose | From `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`; a shell value is ignored. |
| `WEB_PORT`, `API_PORT`, `LISTING_SOURCE_PORT`, `MOCK_LLM_PORT` | `3000`, `8000`, `4002`, `4001` | Host ports. |

## Which LLM, and how to switch

The default is the provided mock LLM. It needs no key and does not summarise: it echoes the
prompt's first 160 characters. Everything was developed and tested against it.

I also ran the system once against a real model, Anthropic's `claude-opus-5-5` through its
OpenAI-compatible endpoint: nine calls, nine usable summaries on the first attempt, 56 to 210
characters, for example "Acme CRM lowered its listed price from $39/mo to $29/mo." The prompt was
not tuned beyond that run.

The client sends only `model` and `messages` with a bearer key, so any OpenAI-compatible endpoint
works (the OpenAI and Ollama commands were not run end to end):

```bash
# Anthropic, through its OpenAI-compatible endpoint
export ANTHROPIC_API_KEY=...     # your key, in this shell only
LLM_BASE_URL=https://api.anthropic.com/v1 LLM_MODEL=claude-opus-5-5 LLM_API_KEY="$ANTHROPIC_API_KEY" docker compose up -d

# OpenAI
export OPENAI_API_KEY=...        # your key, in this shell only
LLM_BASE_URL=https://api.openai.com/v1 LLM_MODEL=gpt-4o-mini LLM_API_KEY="$OPENAI_API_KEY" docker compose up -d

# Ollama on the host (Linux: Ollama must listen beyond 127.0.0.1, e.g. OLLAMA_HOST=0.0.0.0).
# Pull the model first: a missing model answers 404, which is not retried.
ollama pull llama3.2
LLM_BASE_URL=http://host.docker.internal:11434/v1 LLM_MODEL=llama3.2 LLM_API_KEY=ollama LLM_TIMEOUT_SECONDS=60 docker compose up -d

# Your own mock or LLM on the host's port 4001: start without the bundled mock (it publishes 4001)
LLM_BASE_URL=http://host.docker.internal:4001/v1 docker compose up -d db migrate api worker web listing-source
```

`docker compose up -d` in a shell without those variables goes back to the mock.

## Pointing at another source

Set `SOURCE_BASE_URL`. From inside the containers the host machine is `host.docker.internal`
(also on Linux). A source on the host's port 4002 collides with the bundled one, so leave that out
or move its port:

```bash
SOURCE_BASE_URL=http://host.docker.internal:4002 docker compose up -d db migrate api worker web mock-llm
SOURCE_BASE_URL=http://host.docker.internal:4002 LISTING_SOURCE_PORT=14002 docker compose up -d
```

A source elsewhere is its URL: `SOURCE_BASE_URL=https://listings.example.com docker compose up -d`.

## The numbers that do not fit

**Polling.** 6,000 competitors every 15 minutes is 6.67 requests per second; the source allows 5,
so a pass takes at least 20 minutes. The most overdue competitor is polled first, so everyone is
equally late; `GET /api/status` and the list page show the lag. In production: about 8 requests
per second agreed with the source, or priority tiers (2,000 every 15 minutes, 4,000 every 30,
about 4.4 per second, 4.8 with retries), a product decision (D9).

**LLM budget.** 2,000 calls a day run out if each of 6,000 competitors changes every three days.
Only a canonical content change calls the LLM (D4); delisting and unchanged relisting get fixed
sentences; a competitor's repeated transition reuses its summary; at most 3 attempts, for
transient errors and unusable answers. Each attempt reserves budget with one conditional upsert,
never refunded, so concurrent calls cannot overshoot. At the cap, summaries wait for 00:00 UTC
while `changedFields` show the change; newest go first and expire after 24 hours. In production:
measure, then batch changes into one call or ask for a higher cap.

**Storage.** Every poll is a row: 6,000 × 96 × 90 ≈ 52 million rows, about 37 million at a
21-minute cycle. Listing text is stored once per distinct version per competitor (D5), so an
unchanged snapshot with the two indexes that cover every row is roughly 180 bytes: about 7 GB for
37 million rows, 9–10 GB for 52 million. Planned: monthly partitions of `snapshots` dropped after
90 days, and an integer competitor key instead of the text id in each row.

## Decisions and what I considered instead

**D1. Two processes, `api` and `worker`.** The rate limit is global, so the scheduler runs once
under an advisory lock while the API scales. *Instead:* FastAPI background tasks (two replicas,
two schedulers); Celery or ARQ with Redis (no global rate limit or fair queue).

**D2. The schedule lives in the database.** The worker claims the most overdue `next_poll_at` with
`FOR UPDATE SKIP LOCKED`; it survives restarts and shares a shortfall evenly. *Instead:* a tick
that enqueues everyone (ticks pile up); an in-memory queue (lost on restart).

**D3. Paced requests that adapt to 429.** Starts are spaced at `SOURCE_MAX_RPS`; a 429 pauses for
`Retry-After` and drops the rate 30%, each clean minute raises it 10%. *Instead:* a static limiter
(steady 429s under a lower real limit); a distributed limiter (unneeded with one worker).

**D4. A change is a difference in the canonical form of the four listing fields** (HTML-unescaped,
whitespace collapsed, prices parsed). Delisting or relisting unchanged is a change with a fixed
sentence, not an LLM call. *Instead:* hashing the raw response minus noise (breaks on
price formats); asking the LLM (spends the cap).

**D5. One narrow row per poll; listing content stored once** in `listing_versions`. *Instead:* one
wide table (several times larger); only changes plus counts (loses individual polls); a
time-series store (more than needed).

**D6. LLM work is an outbox in PostgreSQL.** A poll commits a `pending` summary and is done; a
separate loop reserves budget, calls with a hard timeout and validates. *Instead:* calling inside
the poll (a slow LLM stalls polling); a broker queue (infrastructure for 2,000 jobs a day).

**D7. An unknown id is accepted and shown `not found`.** A 404 cannot tell unknown from
temporarily gone. *Instead:* checking on add (false rejections); removing after N misses.

**D8. A thin LLM client on httpx and Pydantic, not the `openai` SDK.** The SDK's hidden retries
leak budget and it does not validate responses. *Instead:* the SDK with `max_retries=0`.

**D9. Polling capacity: degrade evenly, show the lag, document the rest** (see above). *Instead:*
building priority tiers now (a product decision I cannot make alone).

**D10. Removing a competitor is a soft delete.** Re-adding the id restores its history.
*Instead:* deleting with history (unrecoverable).

## Left out on purpose, and known limitations

**Left out on purpose:**

- Authentication (the brief assumes one internal user).
- Cloud deployment, the third bonus item; the other two (PostgreSQL with Alembic migrations,
  Dockerfiles with a Compose file) are done.
- Partitioning and retention (planned above); purging removed competitors.
- Priority tiers (D9).
- Rate limiting across several workers.
- CI, visual design, live push (views refetch every 5 seconds).

**Known limitations:**

- The advisory lock has no watchdog: after a database failover two workers could briefly overlap.
- A failed poll's card shows only the failure, not the last listing.
- A reused summary is only as good as the first.
- A single 404 counts as delisted, without confirmation.
- An unknown price format may report a formatting-only change.

## Development

| Target | What it does |
| --- | --- |
| `make up` / `make down` | `docker compose up --build -d` / `docker compose down`. |
| `make migrate` | `docker compose run --rm migrate`. |
| `make lint` | ruff, mypy (strict), frontend typecheck and ESLint. |
| `make test` | Lint plus pytest, then the frontend's typecheck, lint, tests and build. |
| `make e2e` | The smoke test in a throwaway Compose project. |
| `make openapi` | Regenerates `backend/openapi.json` and the frontend's API types. |

Local tooling: [uv](https://docs.astral.sh/uv/) with Python 3.14, Node 26, and Docker. Tests cover
pure code, a real PostgreSQL, the API and the frontend; the smoke test relies on the bundled
fixtures. `make e2e` uses the main stack's ports, so stop it first.

## AI tools

I built this with Claude Code: a coordinator on Claude Fable 5.2 for design, plan and final review,
one implementing subagent per task (Claude Opus 5.5 or Claude Sonnet 5.5) and a separate
independent reviewer per task, and context7 for current library documentation.

Where I overrode the AI:

- It recommended TypeScript for the backend, the assignment's stated preference. I chose Python.
- It recommended a hard delete on "remove". I chose a soft delete, so that history survives a
  re-add (D10).
- It suggested not adding an index for the summariser's queue. I asked for one and, after it was
  measured on 5 million rows, chose the two-column variant.

Two things the independent reviews caught:

- The rate limiter could grant two requests back to back when a 429 pause ended.
- The timeline never refreshed a snapshot it had already shown, so a late summary was never
  displayed.
