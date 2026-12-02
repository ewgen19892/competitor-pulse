#!/usr/bin/env python3
"""End-to-end smoke test of the running compose stack, standard library only.

It drives the bundled listing source and mock LLM through their /control endpoints, so it
expects those two, not a grader's own instances. It is the only code that knows the bundled
fixtures: `acme-crm` goes from $39/mo to $29/mo two versions after its first, then changes its
tagline, then its description.

Summaries are reused when a competitor repeats a transition it has made before, so checks 4 to 6
need a database in which acme-crm has no history: `make e2e` runs against a fresh one.

Environment: API_URL, SOURCE_URL, LLM_URL, WEB_URL (the published ports) and SMOKE_WAIT_SECONDS
(how long the stack may take to come up). Exits 1 on the first failed check.
"""

import contextlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

API_URL = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
SOURCE_URL = os.environ.get("SOURCE_URL", "http://localhost:4002").rstrip("/")
LLM_URL = os.environ.get("LLM_URL", "http://localhost:4001").rstrip("/")
WEB_URL = os.environ.get("WEB_URL", "http://localhost:3000").rstrip("/")
STARTUP_WAIT = float(os.environ.get("SMOKE_WAIT_SECONDS", "120"))

COMPETITOR = "acme-crm"
UNKNOWN = "zzz-not-a-listing"
EXPECTED_PRICE_CHANGE = [{"field": "price", "from": "$39/mo", "to": "$29/mo"}]
QUIET_SOURCE = {
    "versionIntervalSeconds": 0,
    "errorRate": 0,
    "timeoutRate": 0,
    "partialRate": 0,
    "slowRate": 0,
}
# A failed call is retried after 30 seconds; this leaves room for the poll that precedes it.
SUMMARY_RETRY_WAIT = 60.0
# How long a call to the mock slowed to 20 seconds stays in flight: the stack's default LLM
# timeout. Check 6 needs two polls inside it, so it only runs at short poll intervals.
SLOW_CALL_SECONDS = 15.0
LISTING_FIELDS = ("title", "tagline", "price", "description")
# Snapshot fields worth printing when a check fails.
SHOWN_FIELDS = (
    "id",
    "outcome",
    "changed",
    "changedFields",
    "summaryStatus",
    "summaryReason",
    "summaryDetail",
    "summaryAttempts",
    "summarySource",
)


class CheckFailed(Exception):
    pass


class CheckSkipped(Exception):
    pass


def call(method: str, url: str, body: Any = None, timeout: float = 10) -> tuple[int, Any]:
    """Status and body (JSON when it parses); HTTP errors are returned, not raised."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    text = raw.decode(errors="replace")
    try:
        return status, json.loads(text) if text else None
    except json.JSONDecodeError:
        return status, text


def expect(method: str, url: str, status: int, body: Any = None) -> Any:
    got, payload = call(method, url, body)
    if got != status:
        raise CheckFailed(f"{method} {url} answered {got}, expected {status}: {payload!r}")
    return payload


def wait_for(what: str, probe: Callable[[], tuple[bool, Any]], timeout: float) -> Any:
    """Poll `probe` until it reports done; on timeout fail with what it last returned."""
    deadline = time.monotonic() + timeout
    last: Any = "nothing yet"
    while True:
        try:
            done, last = probe()
        except (urllib.error.URLError, OSError) as error:
            done, last = False, f"{type(error).__name__}: {error}"
        if done:
            return last
        if time.monotonic() >= deadline:
            raise CheckFailed(f"{what} not seen within {timeout:.0f}s; last seen: {shown(last)}")
        time.sleep(1)


def shown(value: Any) -> str:
    if isinstance(value, list) and value and isinstance(value[0], dict) and "outcome" in value[0]:
        value = [{key: item.get(key) for key in SHOWN_FIELDS} for item in value]
    text = value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= 3000 else text[:3000] + "..."


def find(items: list[dict[str, Any]], snapshot_id: int) -> dict[str, Any]:
    return next(item for item in items if item["id"] == snapshot_id)


class Smoke:
    def __init__(self) -> None:
        self.poll_interval = 30.0
        self.baseline = 0  # snapshots up to this id predate the run
        self.mark = 0  # the newest snapshot a check has already looked at
        self.added: list[str] = []
        self.calls = 0  # the mock's callCount after the last check that looked at it

    # Helpers

    def poll_wait(self, polls: int) -> float:
        """Long enough for `polls` polls at the stack's interval, plus slack for source latency."""
        return polls * self.poll_interval + 30

    def snapshots(self, competitor: str = COMPETITOR) -> list[dict[str, Any]]:
        """This run's snapshots of a competitor, newest first."""
        items = expect("GET", f"{API_URL}/api/competitors/{competitor}/snapshots", 200)
        return [item for item in items if item["id"] > self.baseline]

    def newer(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [item for item in items if item["id"] > self.mark]

    def call_count(self) -> int:
        return int(expect("GET", f"{LLM_URL}/control/stats", 200)["callCount"])

    def add(self, competitor: str) -> None:
        status, payload = call("POST", f"{API_URL}/api/competitors", {"id": competitor})
        if status == 409:
            raise CheckFailed(f"{competitor} is already tracked; remove it before the smoke test")
        if status != 201:
            raise CheckFailed(f"adding {competitor} answered {status}: {payload!r}")
        self.added.append(competitor)

    def advance(self, steps: int) -> None:
        expect("POST", f"{SOURCE_URL}/control/advance", 200, {"id": COMPETITOR, "steps": steps})

    def wait_for_change(self) -> dict[str, Any]:
        """The first changed snapshot after the mark; it becomes the new mark."""

        def probe() -> tuple[bool, Any]:
            items = self.newer(self.snapshots())
            changed = [item for item in items if item["changed"]]
            return bool(changed), changed[-1] if changed else items

        snapshot: dict[str, Any] = wait_for("a changed snapshot", probe, self.poll_wait(2))
        self.mark = snapshot["id"]
        return snapshot

    def wait_for_summary(self, snapshot_id: int, timeout: float) -> dict[str, Any]:
        def probe() -> tuple[bool, Any]:
            snapshot = next(item for item in self.snapshots() if item["id"] == snapshot_id)
            return snapshot["summaryStatus"] == "ready" and bool(snapshot["summary"]), snapshot

        ready: dict[str, Any] = wait_for(
            f"a ready summary of snapshot {snapshot_id}", probe, timeout
        )
        return ready

    # Checks, in order; each returns a short note for its PASS line

    def check_health(self) -> str:
        urls = (f"{API_URL}/api/health", f"{SOURCE_URL}/health", f"{LLM_URL}/health")

        def probe() -> tuple[bool, Any]:
            answers: dict[str, Any] = {}
            for url in urls:
                try:
                    answers[url] = call("GET", url, timeout=5)[0]
                except (urllib.error.URLError, OSError) as error:
                    answers[url] = f"{type(error).__name__}: {error}"
            return all(answer == 200 for answer in answers.values()), answers

        wait_for("three healthy services", probe, STARTUP_WAIT)
        expect("POST", f"{SOURCE_URL}/control/reset", 200)
        expect("POST", f"{LLM_URL}/control/reset", 200)
        expect("POST", f"{SOURCE_URL}/control/configure", 200, QUIET_SOURCE)
        self.poll_interval = float(
            expect("GET", f"{API_URL}/api/status", 200)["pollIntervalSeconds"]
        )
        return f"poll interval {self.poll_interval:g}s"

    def check_first_snapshot(self) -> str:
        self.add(COMPETITOR)
        history = expect("GET", f"{API_URL}/api/competitors/{COMPETITOR}/snapshots", 200)
        self.baseline = self.mark = max((item["id"] for item in history), default=0)

        def probe() -> tuple[bool, Any]:
            items = self.snapshots()
            settled = any(item["outcome"] == "ok" for item in items) and all(
                item["summaryStatus"] != "pending" for item in items
            )
            return settled, items

        items = wait_for("an ok snapshot with no pending summary", probe, self.poll_wait(2))
        self.mark = items[0]["id"]
        self.calls = self.call_count()
        return f"snapshot {self.mark}, mock callCount {self.calls}"

    def check_unchanged_polls(self) -> str:
        def probe() -> tuple[bool, Any]:
            items = self.newer(self.snapshots())
            ok = [item for item in items if item["outcome"] == "ok"]
            if any(item["changed"] for item in ok):
                raise CheckFailed(f"an unchanged listing was reported changed: {shown(items)}")
            return len(ok) >= 3, items

        items = wait_for("three more ok snapshots", probe, self.poll_wait(4))
        self.mark = items[0]["id"]
        calls = self.call_count()
        if calls != self.calls:
            raise CheckFailed(f"mock callCount moved from {self.calls} to {calls} without a change")
        return f"{len(items)} unchanged snapshots, callCount still {calls}"

    def check_price_change(self) -> str:
        self.advance(2)
        snapshot = self.wait_for_change()
        if snapshot["changedFields"] != EXPECTED_PRICE_CHANGE:
            raise CheckFailed(f"changedFields {snapshot['changedFields']!r}")
        snapshot = self.wait_for_summary(snapshot["id"], SUMMARY_RETRY_WAIT)
        if snapshot["summarySource"] == "reused":
            raise CheckFailed(
                "the summary was reused from an earlier run against this database;"
                " run the smoke test against a fresh database (make e2e does)"
            )
        calls = self.call_count()
        if calls != self.calls + 1:
            raise CheckFailed(f"mock callCount went from {self.calls} to {calls}, expected +1")
        self.calls = calls
        return f"snapshot {snapshot['id']}: {snapshot['summary'][:60]!r}..."

    def check_llm_failure(self) -> str:
        expect("POST", f"{LLM_URL}/control/configure", 200, {"failNext": 1})
        self.advance(1)
        changed = self.wait_for_change()

        def probe() -> tuple[bool, Any]:
            snapshot = find(self.snapshots(), changed["id"])
            if any(not snapshot[key] for key in LISTING_FIELDS) or snapshot["summary"] is not None:
                raise CheckFailed(f"expected listing fields and no summary: {shown(snapshot)}")
            if snapshot["summaryStatus"] != "pending":
                raise CheckFailed(f"the summary left pending without a failure: {shown(snapshot)}")
            failed = snapshot["summaryReason"] == "retry_scheduled" and bool(
                snapshot["summaryDetail"]
            )
            return failed, snapshot

        failed = wait_for("the failed call as a visible retry", probe, SUMMARY_RETRY_WAIT / 2)
        ready = self.wait_for_summary(changed["id"], SUMMARY_RETRY_WAIT)
        calls = self.call_count()
        # The mock counts only the calls it answered, so the failed one adds nothing.
        if calls != self.calls + 1:
            raise CheckFailed(f"mock callCount went from {self.calls} to {calls}, expected +1")
        self.calls = calls
        return (
            f"snapshot {ready['id']} kept with reason retry_scheduled"
            f" ({failed['summaryDetail']}), then summarised"
        )

    def check_slow_llm(self) -> str:
        if 2 * self.poll_interval + 3 > SLOW_CALL_SECONDS:
            raise CheckSkipped(
                f"two polls at a {self.poll_interval:g}s interval do not fit inside a"
                f" {SLOW_CALL_SECONDS:g}s LLM call; run with POLL_INTERVAL_SECONDS=5 (make e2e)"
            )
        expect("POST", f"{LLM_URL}/control/configure", 200, {"latencyMs": 20000})
        self.advance(2)
        changed = self.wait_for_change()

        def in_flight(snapshot: dict[str, Any]) -> bool:
            # The attempt is counted before the call; its outcome replaces the reason.
            return bool(
                snapshot["summaryStatus"] == "pending"
                and snapshot["summaryReason"] == "queued"
                and snapshot["summaryAttempts"] == 1
            )

        def call_started() -> tuple[bool, Any]:
            items = self.snapshots()
            snapshot = find(items, changed["id"])
            if snapshot["summaryStatus"] != "pending" or snapshot["summaryAttempts"] > 1:
                raise CheckFailed(f"the slow call was never seen in flight: {shown(snapshot)}")
            return in_flight(snapshot), items

        # Only polls recorded after the call was seen running count.
        self.mark = wait_for("the slow LLM call in flight", call_started, 10)[0]["id"]

        def polls_during_call() -> tuple[bool, Any]:
            items = self.snapshots()
            # Polls first: a second poll recorded as the call ends still counts.
            if len(self.newer(items)) >= 2:
                return True, items
            if not in_flight(find(items, changed["id"])):
                raise CheckFailed(
                    f"the call ended after {len(self.newer(items))} poll(s) instead of 2:"
                    f" {shown(items)}"
                )
            return False, items

        # The end of the call fails the probe; the deadline is only a backstop.
        items = wait_for("two polls during the slow call", polls_during_call, 2 * SLOW_CALL_SECONDS)
        expect("POST", f"{LLM_URL}/control/reset", 200)
        polls = len(self.newer(items))
        self.mark = items[0]["id"]
        return f"{polls} polls while the summary call of snapshot {changed['id']} was in flight"

    def check_unknown_id(self) -> str:
        self.add(UNKNOWN)

        def probe() -> tuple[bool, Any]:
            items = self.snapshots(UNKNOWN)
            listed = expect("GET", f"{API_URL}/api/competitors", 200)
            entry = next((item for item in listed if item["id"] == UNKNOWN), None)
            found = any(item["outcome"] == "not_found" for item in items)
            return found and entry is not None and entry["status"] == "not_found", [items, entry]

        wait_for("a not_found snapshot and status", probe, self.poll_wait(2))
        expect("DELETE", f"{API_URL}/api/competitors/{UNKNOWN}", 204)
        self.added.remove(UNKNOWN)
        listed = expect("GET", f"{API_URL}/api/competitors", 200)
        if any(item["id"] == UNKNOWN for item in listed):
            raise CheckFailed(f"{UNKNOWN} is still listed after removal: {listed!r}")
        return "not_found shown, then removed"

    def check_no_rate_limit(self) -> str:
        stats = expect("GET", f"{SOURCE_URL}/control/stats", 200)
        if stats["byStatus"].get("429"):
            raise CheckFailed(f"the source answered 429: {stats['byStatus']!r}")
        return f"source answers by status {stats['byStatus']}"

    def check_web(self) -> str:
        status, page = call("GET", f"{WEB_URL}/")
        if status != 200 or not isinstance(page, str) or '<div id="root">' not in page:
            raise CheckFailed(f"GET / answered {status}: {str(page)[:300]!r}")
        expect("GET", f"{WEB_URL}/api/health", 200)
        return "SPA served, /api proxied"

    def clean_up(self) -> None:
        """Remove what the run added and reset both helpers; best effort, never raises."""
        steps: list[tuple[str, str]] = [
            ("DELETE", f"{API_URL}/api/competitors/{competitor}") for competitor in self.added
        ]
        steps += [("POST", f"{SOURCE_URL}/control/reset"), ("POST", f"{LLM_URL}/control/reset")]
        for method, url in steps:
            with contextlib.suppress(urllib.error.URLError, OSError):
                call(method, url)


def main() -> int:
    smoke = Smoke()
    checks = [
        ("services healthy, helpers reset and quiet", smoke.check_health),
        ("first snapshot settles", smoke.check_first_snapshot),
        ("unchanged polls cost no LLM call", smoke.check_unchanged_polls),
        ("price change detected and summarised", smoke.check_price_change),
        ("failed LLM call keeps the snapshot, retry summarises", smoke.check_llm_failure),
        ("slow LLM does not block polling", smoke.check_slow_llm),
        ("unknown id shows not_found and can be removed", smoke.check_unknown_id),
        ("source never rate-limited us", smoke.check_no_rate_limit),
        ("web serves the SPA and proxies /api", smoke.check_web),
    ]
    failed = False
    try:
        for number, (name, check) in enumerate(checks, start=1):
            if failed:
                print(f"SKIP {number}. {name}: an earlier check failed", flush=True)
                continue
            started = time.monotonic()
            try:
                note = check()
            except CheckSkipped as reason:
                print(f"SKIP {number}. {name}: {reason}", flush=True)
            except (
                CheckFailed,
                urllib.error.URLError,
                OSError,
                KeyError,
                TypeError,
                StopIteration,
            ) as error:
                failed = True
                print(f"FAIL {number}. {name}: {type(error).__name__}: {error}", flush=True)
            else:
                elapsed = time.monotonic() - started
                print(f"PASS {number}. {name} ({elapsed:.1f}s): {note}", flush=True)
    finally:
        smoke.clean_up()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
