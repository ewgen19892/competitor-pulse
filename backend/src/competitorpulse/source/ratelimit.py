"""Global pacing gate for requests to the source."""

import asyncio
import logging
import time
from typing import Final, Protocol

logger = logging.getLogger(__name__)


class Clock(Protocol):
    def now(self) -> float: ...

    async def sleep(self, seconds: float) -> None: ...


class MonotonicClock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class AdaptiveRateLimiter:
    """Evenly spaced request starts; a 429 pauses everyone and slows the rate down.

    Only the event loop thread may use it: state is mutated without locks, which is
    safe because no `await` happens between reading and updating it.
    """

    STEP_DOWN: Final = 0.7
    STEP_UP: Final = 1.1
    STEP_UP_AFTER_SECONDS: Final = 60.0
    MIN_RPS: Final = 0.2
    MAX_PAUSE_SECONDS: Final = 60.0

    def __init__(self, max_rps: float, clock: Clock | None = None) -> None:
        self._max_rps = max_rps
        self._clock: Clock = clock or MonotonicClock()
        self._rps = max_rps
        self._next_slot = float("-inf")
        self._paused_until = float("-inf")
        self._last_step_down = float("-inf")
        self._last_grant = float("-inf")
        # Start of the current quiet period: the last 429 or the last step.
        self._quiet_since = self._clock.now()

    @property
    def current_rps(self) -> float:
        return self._rps

    async def acquire(self) -> float:
        """Wait for the next slot and return the clock time at which it was granted.

        Invariant: a grant never falls inside a pause and is at least `1 / rps` after
        the previous grant. Slots are only reservations to sleep until; the invariant
        is re-checked on waking, since a 429 may have changed the pause or the rate.
        """
        while True:
            self._step_up_if_quiet()
            now = self._clock.now()
            if now < self._paused_until:
                await self._clock.sleep(self._paused_until - now)
                continue
            slot = max(self._next_slot, now, self._earliest_after_last_grant())
            self._next_slot = slot + 1 / self._rps
            if slot > now:
                await self._clock.sleep(slot - now)
                now = self._clock.now()
                if now < self._paused_until or now < self._earliest_after_last_grant():
                    continue
            self._last_grant = now
            return now

    def on_rate_limited(self, retry_after: float, started_at: float) -> None:
        """Pause all requests and, once per burst, slow down.

        `started_at` is the value `acquire` returned for the request that got the 429.
        Requests started before the last step down belong to the same burst.
        """
        now = self._clock.now()
        pause = min(max(retry_after, 0.0), self.MAX_PAUSE_SECONDS)
        self._paused_until = max(self._paused_until, now + pause)
        # Reservations made before the 429 may be stale; `acquire` re-validates on waking.
        self._next_slot = self._paused_until
        self._quiet_since = now
        if started_at >= self._last_step_down:
            self._last_step_down = now
            self._rps = max(self.MIN_RPS, self._rps * self.STEP_DOWN)
            logger.info("Source rate limited, rate lowered to %.3f rps", self._rps)

    def _earliest_after_last_grant(self) -> float:
        # The epsilon absorbs float error accumulated by clock arithmetic.
        return self._last_grant + 1 / self._rps - 1e-9

    def _step_up_if_quiet(self) -> None:
        now = self._clock.now()
        # The epsilon absorbs float error in `now - quiet_since` at exactly one period.
        while now - self._quiet_since >= self.STEP_UP_AFTER_SECONDS - 1e-9:
            if self._rps >= self._max_rps:
                self._quiet_since = now
                return
            self._rps = min(self._max_rps, self._rps * self.STEP_UP)
            self._quiet_since += self.STEP_UP_AFTER_SECONDS
            logger.info("Source quiet, rate raised to %.3f rps", self._rps)
