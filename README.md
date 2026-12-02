# CompetitorPulse

CompetitorPulse tracks competitor product listings: a worker polls an unreliable listing source
within its rate limit, decides whether each poll changed something a product manager cares about,
and has an LLM summarise that change under a hard daily call cap. Every poll is kept, whether it
was unchanged, changed or failed, and a small React UI shows each competitor's history as a
timeline, newest first. The backend is Python 3.14 (FastAPI, SQLAlchemy, PostgreSQL 18 with
Alembic migrations), and the whole system starts with `docker compose up`.

## Run it

Docker Engine with Compose v2 is the only requirement. You do not need a `.env` file: every
setting has a default. The commands below assume a POSIX shell (macOS, Linux, WSL).

```bash
docker compose up                # add -d to run in the background
```

The first run builds two images (`competitorpulse-backend`, `competitorpulse-web`); add `--build`
to rebuild them after changing the code. Then:

| What | URL |
| --- | --- |
| UI | http://localhost:3000 |
| API (and its OpenAPI docs at `/docs`) | http://localhost:8000 |
| Listing source (the provided one, unmodified) | http://localhost:4002 |
| Mock LLM (the provided one, unmodified) | http://localhost:4001 |

Services: `db` (PostgreSQL 18), `migrate`, `api`, `worker`, `web` (nginx serving the SPA and
proxying `/api`), `listing-source` and `mock-llm`. The database is not published on the host.

**Database setup is one command, and it runs by itself.** `migrate` is a one-shot service that runs
`alembic upgrade head` after the database is healthy; `api` and `worker` start only after it exits
successfully. To run the migrations alone:

```bash
docker compose run --rm migrate          # same as: make migrate
```

Against a PostgreSQL of your own, outside Docker:
`cd backend && DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname uv run alembic upgrade head`.

**Ports already in use?** Every published port can be moved:

```bash
WEB_PORT=13000 API_PORT=18000 LISTING_SOURCE_PORT=14002 MOCK_LLM_PORT=14001 docker compose up -d
```

Use the moved ports in the URLs and `curl` commands below.

**Stop and wipe.** `docker compose down` stops everything and keeps the database volume;
`docker compose down -v` also deletes the database.

## Try it

With the stack running (the poll interval in Compose is 30 seconds), put the source back at the
first version of every listing and stop its automatic changes, so that listings change only when
you ask. By default it moves every listing to its next version every 120 seconds; the steps below
assume they start from the first one. Its noise fields, format variants and random failures stay on.

```bash
curl -X POST localhost:4002/control/reset
curl -X POST localhost:4002/control/configure -d '{"versionIntervalSeconds": 0}'
```

Track three competitors (the form in the UI does the same):

```bash
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "acme-crm"}'
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "ferry-pay"}'
curl -X POST localhost:8000/api/competitors -H 'Content-Type: application/json' -d '{"id": "zzz-typo"}'
```

New competitors are polled at once. `acme-crm` and `ferry-pay` get a first snapshot ("First
snapshot — nothing to compare with yet."); `zzz-typo` shows the status `not found` and the line
"The source has no listing for this id (404)."

Open http://localhost:3000/competitors/acme-crm. Every 30 seconds a new card appears with
"No change since the previous snapshot." (now and then a failed poll, which the source injects),
even though the raw response differs on every request. `curl localhost:4001/control/stats` shows
that the mock LLM has not been called. Each step below shows up on the next poll, within about 30
seconds; run them in order, because they rely on the bundled fixtures.

| To see | Run | What appears |
| --- | --- | --- |
| A change and its summary | `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 2}'` | A card with `price: $39/mo → $29/mo` and the mock's summary; the list shows "changed just now". |
| An LLM failure, retried | `curl -X POST localhost:4001/control/configure -d '{"failNext": 1}'` then `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 1}'` | The tagline change with "The LLM call failed (HTTP 500); retrying."; about 30 seconds later, the summary. |
| A slow LLM | `curl -X POST localhost:4001/control/configure -d '{"latencyMs": 20000}'` then `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 2}'` | The description change with "Summary is being generated." After 15 seconds: "The LLM call failed (no response within 15s); retrying." Polling carries on meanwhile. Run `curl -X POST localhost:4001/control/reset` and the retry 30 seconds later succeeds. |
| A listing disappearing | `curl -X POST localhost:4002/control/advance -d '{"id": "ferry-pay", "steps": 2}'` | "Delisted" with "The listing is no longer available at the source."; the list shows `delisted`. No LLM call. |
| A listing coming back | `curl -X POST localhost:4002/control/advance -d '{"id": "ferry-pay", "steps": 2}'` again | "Relisted" with "The listing is available again; its content is unchanged." No LLM call. |
| An LLM that keeps failing | `curl -X POST localhost:4001/control/configure -d '{"failNext": 3}'` then `curl -X POST localhost:4002/control/advance -d '{"id": "ferry-pay", "steps": 1}'` | `price: $49/mo → $59/mo`. After three attempts, about 2.5 minutes: "No summary: the LLM failed after 3 attempts." |
| Failed polls | `curl -X POST localhost:4002/control/configure -d '{"failNext": 3}'` | Cards such as "The poll failed: HTTP 500." with no listing fields. |
| The daily cap | `LLM_DAILY_CALL_CAP=0 docker compose up -d` (re-runs `migrate` and recreates `api` and `worker`; the helpers keep their settings), then `curl -X POST localhost:4002/control/advance -d '{"id": "acme-crm", "steps": 1}'` | "Daily LLM budget is used up; the summary will be generated after 00:00 UTC." The change and its changed fields are still recorded. A plain `docker compose up -d` restores the cap of 2,000, but a summary already deferred still waits for 00:00 UTC. |

`curl -X POST localhost:4002/control/reset` and `curl -X POST localhost:4001/control/reset` put
both helpers back to their defaults. The source reset is itself a change (each listing returns to
its first version). A transition that already has a summary is not sent to the LLM again: a
competitor repeating it gets a copy of the stored summary.

## API

JSON in camelCase; `backend/openapi.json` is the full schema, and http://localhost:8000/docs
renders it. The first four endpoints are the assignment's contract, with its shapes and status
codes; the other fields and endpoints are additions.

| Endpoint | Behaviour |
| --- | --- |
| `GET /api/competitors` | 200, tracked competitors in the order they were added: `id`, `createdAt`, `status` (`pending`, `active`, `failing`, `delisted`, `not_found`), `lastPolledAt`, `lastChangedAt`, `changedLast24h`. |
| `POST /api/competitors` `{"id": "..."}` | 201 with the competitor. The id is trimmed and must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (case is kept), otherwise 422. Already tracked: 409. A removed id is restored with its history (201). |
| `DELETE /api/competitors/{id}` | 204. The competitor is hidden and no longer polled; its history is kept. Not tracked: 404. |
| `GET /api/competitors/{id}/snapshots` | 200, newest first. Not tracked: 404. |
| `GET /api/status` | Poll interval, tracked and overdue counts, how far behind the most overdue competitor is, and LLM calls used today against the cap. |
| `GET /api/health` | 200 when the database answers, 503 otherwise. |

A **Snapshot** has `id`, `fetchedAt`, `outcome` (`ok`, `not_found`, `incomplete`, `http_error`,
`timeout`, `network_error`, `invalid_response`), `detail` (why a poll failed), `title`, `tagline`,
`price`, `description`, `changed`, `changeKind` (`content`, `delisted`, `relisted`),
`changedFields` (`[{"field": "price", "from": "$39/mo", "to": "$29/mo"}]`), `summary`,
`summaryStatus` (`none`, `pending`, `ready`, `failed`), `summarySource` (`llm`, `reused`,
`system`), `summaryReason`, `summaryDetail` and `summaryAttempts`. The four listing fields are
`null` unless `outcome` is `ok`; `price` is the canonical display form (`$29/mo`, `€8/seat/mo`,
`Free`).

**Paging.** Without parameters the endpoint returns the whole history, as the contract reads, up to
10,000 rows (90 days at the production interval is about 8,600). `limit` (1–10,000) and `before`
(the id of the oldest snapshot already received) page backwards; the UI asks for 100 at a time.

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

Environment variables, validated when each process starts. Compose passes them through from your
shell or from a `.env` file next to `compose.yaml` (`cp .env.example .env`); the application
itself never reads a `.env` file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOURCE_BASE_URL` | `http://listing-source:4002` | Where listings are fetched (`GET {base}/listings/{id}`). |
| `POLL_INTERVAL_SECONDS` | `30` in Compose, `900` in code | Target interval per competitor: no more often than this (a failed poll is retried sooner), later when capacity is short. |
| `SOURCE_MAX_RPS` | `5` | Ceiling for the request rate to the source. |
| `SOURCE_TIMEOUT_SECONDS` | `10` | Per request. The source's 8-second slow answers succeed; its 60-second hangs time out. |
| `POLL_MAX_CONCURRENCY` | `50` | Source requests in flight. |
| `POLL_RETRY_BASE_SECONDS` | `30` | After a failed poll the next one comes sooner: 30 s, doubling, never later than the interval. |
| `LLM_BASE_URL` | `http://mock-llm:4001/v1` | Any OpenAI-compatible endpoint; `{base}/chat/completions` is called. |
| `LLM_API_KEY` | `mock-key` | Sent as `Authorization: Bearer`. |
| `LLM_MODEL` | `mock-llm` | |
| `LLM_TIMEOUT_SECONDS` | `15` | Per call, end to end. Below the mock's 20-second example delay, so that setting gives a clean timeout. |
| `LLM_MAX_ATTEMPTS` | `3` | Per summary, counting the first. |
| `LLM_DAILY_CALL_CAP` | `2000` | Calls per UTC day. `0` makes no calls at all. |
| `LLM_MAX_CONCURRENCY` | `4` | LLM calls in flight. |
| `SUMMARY_MAX_AGE_HOURS` | `24` | After this a pending summary expires. |
| `LOG_LEVEL` | `INFO` | |
| `DATABASE_URL` | built by Compose | `postgresql+psycopg://...`. Compose builds it from `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` (all `competitorpulse`) and ignores a `DATABASE_URL` in your shell. |
| `WEB_PORT`, `API_PORT`, `LISTING_SOURCE_PORT`, `MOCK_LLM_PORT` | `3000`, `8000`, `4002`, `4001` | Published host ports (Compose only). |

## Which LLM, and how to switch

**The default is the provided mock LLM.** It needs no key, but it does not summarise: it answers
`Mock AI summary (not a real model). Based on what you sent: "..."` with the first 160 characters
of the prompt. The prompt opens with the facts (`Competitor "acme-crm" (Acme CRM): the listing
changed.`, then one line per field such as `price: "$39/mo" -> "$29/mo"`), so the echo is still
informative, but these are not real summaries.

The mock is the LLM used for this submission: everything was developed and tested against it. No
real model's output was evaluated, so the prompt has not been tuned on real summaries.

The client speaks plain OpenAI Chat Completions (`model` and `messages` only, a bearer key), so any
compatible endpoint works. Pass the key through the environment of the shell you start Compose
from; never put it in a file that is committed (`.env` is git-ignored, but the shell is safer).

```bash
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

`docker compose up -d` with changed variables re-runs `migrate` and recreates `api` and `worker`;
the database and the helpers stay as they are. Go back to the mock by running
`docker compose up -d` in a shell without those variables.

## Pointing at another source

Set `SOURCE_BASE_URL`. From inside the containers the host is `host.docker.internal` (mapped for
`api` and `worker`, so it also works on Linux). If your source runs on the host's port 4002, the
bundled one would collide with it, and a port that cannot be published stops `docker compose up`
as a whole. Either start without the bundled helper by naming the services:

```bash
SOURCE_BASE_URL=http://host.docker.internal:4002 docker compose up -d db migrate api worker web mock-llm
```

(with your own LLM on the host as well, add its `LLM_BASE_URL` and leave out `mock-llm` too)

or keep the bundled helpers and move their published ports out of the way:

```bash
SOURCE_BASE_URL=http://host.docker.internal:4002 LISTING_SOURCE_PORT=14002 docker compose up -d
```

A source elsewhere is just its URL: `SOURCE_BASE_URL=https://listings.example.com docker compose up -d`.
`api` and `worker` do not depend on the bundled helpers, so they start whether or not those run.
Ids are sent to the source as typed (URL-encoded, case kept), and nothing but the smoke test
depends on the bundled fixtures.

## The numbers that do not fit

**Polling.** 6,000 competitors every 15 minutes is 6,000 / 900 s = 6.67 requests per second; the
source allows 5. A full pass therefore takes at least 6,000 / 5 = 1,200 s = 20 minutes, and about
21–22 with failed polls being retried sooner. The system degrades evenly instead of building a
backlog: the schedule is a `next_poll_at` per competitor and the worker always claims the most
overdue one, so when everyone is late, everyone is late by the same amount and nobody starves. The
configured interval means "no more often than". The lag is visible: `GET /api/status` reports it
and the list page says so ("Polling is behind: the oldest poll is 6m overdue."). In production I
would do one of two things, and both need someone outside engineering: agree a higher limit with
the source (about 8 requests per second covers 6.67 plus retries and headroom), or split
competitors into priority tiers, for example 2,000 every 15 minutes and 4,000 every 30 minutes,
which is 2.22 + 2.22 = 4.44 requests per second, about 4.8 with retries. Who goes into which tier
is a product decision, so tiers are not built.

**LLM budget.** 2,000 calls a day is one every 43 seconds, shared by 6,000 competitors: if each
changed once every three days the cap would already be used up. What keeps calls down:

- Only a real content change calls the LLM. The four fields are compared in canonical form, so
  noise fields, format variants, HTML entities, whitespace and price formats (`$39/mo`,
  `$39 / month`, `USD 39 per month`, `$39.00/mo`) never do.
- A listing that disappears, or comes back unchanged, gets a fixed sentence and no call.
- Failed and incomplete polls are never compared with anything, so they cannot produce a change.
- A transition the competitor has made before (a tagline flipping back and forth) reuses the stored
  summary.
- At most 3 attempts per summary, and only for timeouts, network errors, 408, 429, 5xx and unusable
  answers; other 4xx (a bad key) are not retried. There is no SDK with hidden retries.

The cap is hard: each attempt reserves one unit with a single conditional upsert on a per-day row
before the call, and the reservation is never refunded, because a timed-out call may still have
been billed. Concurrent reservations cannot overshoot it. When it is reached, every due pending
summary is marked `daily_cap_reached` and waits for 00:00 UTC; the snapshot, its `changed` flag and
its `changedFields` are already stored, so the user sees what changed without the LLM. Summaries
are taken newest first and expire after 24 hours, so under sustained overload fresh changes win
over stale ones. If production change volume really exceeded the cap, I would first measure it,
then summarise several changes in one call (per competitor, or a batch of competitors) or ask
finance for a higher cap with the measured numbers in hand.

**Storage.** Every poll is a row, including unchanged and failed ones, because the brief wants them
visible for 90 days. That is 6,000 × 96 × 90 ≈ 52 million rows if the 15-minute target were met,
about 37 million at the achievable 21-minute cycle. The listing text is not in those rows: each
distinct listing is stored once per competitor in `listing_versions`, and a snapshot points at it.
An unchanged snapshot is about 112 bytes of row data (measured with `pg_column_size` on the running
stack); with tuple overhead and the two indexes that cover every row (the primary key and
`(competitor_id, id DESC)` for the timeline) that is roughly 180 bytes, so about 7 GB for
37 million rows and 9–10 GB for 52 million. Copying the four text fields into every row would make
it several times larger. Not built, but planned: range-partition `snapshots` by month on
`fetched_at` and enforce retention by dropping whole partitions older than 90 days (instant, no
vacuum debt, unlike deleting millions of rows), and replace the text competitor id in each row with
an integer key.

## Decisions and what I considered instead

**D1. Two processes from one image, `api` and `worker`.** The rate limit is global, so the scheduler
must run exactly once, while the API should be free to restart and scale; a slow source or LLM never
touches API latency. A PostgreSQL advisory lock makes a second worker stand by. *Instead:* FastAPI
background tasks (two API replicas would mean two schedulers); Celery or ARQ with Redis (more
infrastructure, and neither gives a global rate limit or a fair queue).

**D2. The schedule lives in the database.** Each competitor has `next_poll_at`; the worker claims the
most overdue one with `FOR UPDATE SKIP LOCKED` and sets its next time in the same statement. It
survives restarts, a new competitor jumps the queue, and a shortfall is shared evenly. *Instead:* a
tick that enqueues everyone every N minutes (at 6,000 competitors a pass outlasts the tick, so ticks
pile up); an in-memory queue (lost on restart).

**D3. Paced requests that adapt to 429.** Request starts are evenly spaced at `SOURCE_MAX_RPS`. On a
429 every request pauses for `Retry-After` (1 second if absent, at most 60) and the rate drops by
30% (one step per burst, floor 0.2 per second); after each clean minute it rises by 10% up to the
ceiling. The graders' source may have a lower limit than ours, and this settles just under it. A
429 is not a poll: nothing is recorded and the competitor keeps its place in the queue. *Instead:* a
static limiter (a steady stream of 429s whenever the real limit is lower); a distributed limiter
(unnecessary at 5 per second with one worker).

**D4. A change is a difference in the canonical form of the four listing fields.** Only `title`,
`tagline`, `price` and `description` are read. Text is HTML-unescaped until stable and its
whitespace collapsed; the price is parsed into amount, currency and period, so every format the
source emits for one price compares equal. The comparison is with the last complete listing. A
listing disappearing (404) or coming back unchanged is also a change, but gets a fixed sentence
instead of an LLM call, because there is nothing for a model to explain and the budget is scarce
(one that comes back with different content is summarised like any other change); this departs
from the letter of "on a change that matters, call the LLM". *Instead:* hashing the raw response
minus known noise (breaks on price formats and spends calls on nothing); asking the LLM whether it
matters (spends the cap, not deterministic).

**D5. One narrow row per poll; listing content stored once.** `snapshots` has a row for every poll
and points at `listing_versions`, where each distinct listing of a competitor is stored once.
*Instead:* one wide table (simpler, several times larger); storing only changes plus "checked N
times" (loses the individual polls the timeline must show); a time-series or columnar store (more
than this needs).

**D6. LLM work is an outbox in PostgreSQL.** A poll commits its snapshot with a `pending` summary and
is done, so the LLM can never lose or delay a poll result. A separate loop in the worker claims
pending rows, reserves budget, calls the LLM with a hard timeout, validates the answer (non-empty,
`finish_reason` `stop`, at most 600 characters) and stores the outcome. *Instead:* calling the LLM
inside the poll (a slow LLM stalls polling); a broker-backed job queue (infrastructure for at most
2,000 jobs a day).

**D7. An unknown id is accepted and its status shown.** The source answers 404 both for an id it
never knew and for a listing that is temporarily gone, so the two cannot be told apart; the
competitor is shown as `not found` and can be removed. *Instead:* checking the source on add and
rejecting (a slow, failing, rate-limited source gives false rejections); removing it after N misses
(surprising).

**D8. A thin LLM client on httpx and Pydantic, not the `openai` SDK.** The SDK retries twice and waits
up to 10 minutes by default, does not validate responses, and brings a second HTTP stack. Here every
hidden retry is a budget leak and "unusable output" must be detected explicitly. *Instead:* the SDK
with `max_retries=0` and a timeout (familiar, but the validation still has to be written).

**D9. Polling capacity: degrade evenly, show the lag, document the rest** (see above). *Instead:*
building priority tiers now (more work everywhere, and a product decision I cannot make alone).

**D10. Removing a competitor is a soft delete.** It is hidden and no longer polled, and its history
comes back if the same id is added again, so an accidental click does not destroy 90 days of
history. The cost is a `removed_at` state that the list, the poller and the summariser respect, and
data that must eventually be purged. *Instead:* deleting the competitor with its history (simplest,
but unrecoverable).

## What was left out on purpose

- Authentication (the brief assumes one internal user).
- Cloud deployment, the third bonus item. The other two are done: PostgreSQL with Alembic
  migrations, and Dockerfiles with a Compose file that starts everything.
- Table partitioning and the retention job (planned above), and purging removed competitors (the
  foreign keys cascade, so it is one `DELETE` per competitor).
- Priority tiers for polling (D9).
- Rate limiting across several workers: one worker holds the lock, which is enough for 5 requests
  per second.
- CI, visual design, and live push to the browser (both views refetch every 5 seconds).

## Known limitations

- The worker's advisory lock has no watchdog. If its database connection dies, the worker keeps
  polling until it is restarted, so after a database failover two workers could briefly overlap and
  exceed the rate limit together.
- A failed poll is stored with `null` listing fields, not the last known values. That is deliberate
  (it obtained no listing), but the card shows only the failure; the previous card has the listing.
- A summary is reused for a repeated identical transition. If the first one was poor, so is the copy.
- A single 404 counts as delisted, with no confirmation poll; a flaky 404 shows as delisted and then
  relisted (no LLM calls are spent on either).
- A price format the parser does not know falls back to the cleaned string, compared ignoring case.
  It never fails, but a new format from another source can report a formatting-only change.
- The smoke test (`scripts/e2e_smoke.py`) knows the bundled fixtures and needs a fresh database,
  because a reused summary would hide the LLM calls it checks. That is why `make e2e` runs in its
  own throwaway Compose project. It uses the same host ports, so stop the main stack first
  (`make down`). Run by hand against the default 30-second interval, its slow-LLM check prints SKIP,
  because two polls do not fit inside one 15-second call.

## Development

| Target | What it does |
| --- | --- |
| `make up` / `make down` | `docker compose up --build -d` / `docker compose down` (keeps the database). |
| `make migrate` | `docker compose run --rm migrate`. |
| `make lint` | ruff, ruff format check, mypy (strict); frontend typecheck and ESLint. |
| `make test` | The full gate: lint plus pytest, then the frontend's typecheck, lint, tests and build. |
| `make e2e` | Starts a throwaway Compose project with a 5-second poll interval, runs the smoke test, removes it. |
| `make openapi` | Regenerates `backend/openapi.json` and the frontend's API types from it. |

Local tooling: [uv](https://docs.astral.sh/uv/) with Python 3.14, Node 26, and Docker (the database
tests start PostgreSQL 18 through testcontainers).

Tests: `backend/tests/unit` (pure code: canonicalisation against every variant the provided source
can emit, the change rule, the rate limiter on a fake clock, both HTTP clients through
`httpx.MockTransport`); `backend/tests/db` (a real PostgreSQL 18 via testcontainers, schema built by
Alembic: recording polls, claim order, the summariser's paths, the cap under concurrency, the worker
lock); `backend/tests/api` (the HTTP API, plus a check that `backend/openapi.json` matches the app);
frontend Vitest tests; and `scripts/e2e_smoke.py` against the running stack.

## AI tools

I built this with Claude Code. A coordinator session on Claude Fable 5.2 did the brainstorming, the
design document, the implementation plan and the final review. Each of the 13 plan tasks was
implemented by a separate subagent (Claude Opus 5.5 or Claude Sonnet 5.5) and then reviewed by a
different, independent subagent that had not seen the implementer's reasoning; blocking findings
were fixed and re-reviewed before the next task started, and minor ones were collected for the
final review. Library documentation was checked through the context7 MCP server rather than taken
from model memory, because most of the stack is on very recent major versions.

Where I overrode the AI:

- It recommended TypeScript for the backend, the assignment's stated preference. I chose Python.
- It recommended a hard delete on "remove". I chose a soft delete, so that history survives a
  re-add (D10).

What the independent reviews caught, for example:

- The rate limiter could grant two requests back to back when a 429 pause ended, breaking the
  spacing it exists to keep.
- The database healthcheck probed over the Unix socket, which reports ready during PostgreSQL's
  first-boot initialisation, before the real server listens on TCP. Migrations could then have
  failed on the first `docker compose up` on a clean machine.
- The timeline could lose a snapshot: new snapshots arriving after "Load older" moved the newest
  window, and a snapshot could fall out of both the polled window and the older pages.
- The whole-branch review found that the timeline never refreshed a snapshot it had already shown,
  so a summary that arrived after its card appeared was never displayed.
