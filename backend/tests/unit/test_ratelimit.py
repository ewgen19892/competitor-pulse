import asyncio
import itertools

import pytest

from competitorpulse.source.ratelimit import AdaptiveRateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    async def sleep(self, seconds: float) -> None:
        self.time += seconds


def make(max_rps: float = 5.0) -> tuple[AdaptiveRateLimiter, FakeClock]:
    clock = FakeClock()
    return AdaptiveRateLimiter(max_rps, clock), clock


async def step_down(limiter: AdaptiveRateLimiter, clock: FakeClock) -> None:
    """One 429 for a request started after the previous step down."""
    started = await limiter.acquire()
    clock.time += 0.01
    limiter.on_rate_limited(0, started)


async def test_requests_are_evenly_paced():
    limiter, clock = make()
    start = clock.now()
    grants = [await limiter.acquire() for _ in range(11)]
    assert clock.now() - start == pytest.approx(2.0)
    gaps = [b - a for a, b in itertools.pairwise(grants)]
    assert gaps == pytest.approx([0.2] * 10)


async def test_429_pauses_everyone():
    limiter, clock = make()
    started = await limiter.acquire()
    limiter.on_rate_limited(2, started)
    pause_end = clock.now() + 2
    assert await limiter.acquire() >= pause_end


async def test_429_steps_the_rate_down():
    limiter, clock = make()
    started = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(1, started)
    assert limiter.current_rps == pytest.approx(3.5)


async def test_a_burst_of_429s_steps_down_once():
    limiter, clock = make()
    starts = [await limiter.acquire() for _ in range(3)]
    clock.time += 0.1
    for started in starts:
        limiter.on_rate_limited(1, started)
    assert limiter.current_rps == pytest.approx(3.5)


async def test_a_later_429_steps_down_again():
    limiter, clock = make()
    first = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(1, first)
    later = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(1, later)
    assert limiter.current_rps == pytest.approx(2.45)


async def test_rate_never_drops_below_the_floor():
    limiter, clock = make()
    for _ in range(30):
        await step_down(limiter, clock)
    assert limiter.current_rps == pytest.approx(0.2)


async def test_rate_recovers_one_step_per_clean_minute():
    limiter, clock = make()
    started = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(0, started)
    assert limiter.current_rps == pytest.approx(3.5)

    clock.time += 60
    await limiter.acquire()
    assert limiter.current_rps == pytest.approx(3.85)

    clock.time += 60
    await limiter.acquire()
    assert limiter.current_rps == pytest.approx(4.235)


async def test_rate_recovers_several_steps_after_a_long_quiet_spell():
    limiter, clock = make()
    started = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(0, started)
    clock.time += 120
    await limiter.acquire()
    assert limiter.current_rps == pytest.approx(4.235)


async def test_rate_never_exceeds_the_maximum():
    limiter, clock = make()
    started = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(0, started)
    clock.time += 60 * 100
    await limiter.acquire()
    assert limiter.current_rps == pytest.approx(5.0)


async def test_pause_is_capped():
    limiter, clock = make()
    started = await limiter.acquire()
    limiter.on_rate_limited(3600, started)
    before = clock.now()
    granted = await limiter.acquire()
    assert before + 59 <= granted <= before + 60 + 1 / limiter.current_rps


async def test_missing_retry_after_is_handled_by_the_caller():
    limiter, clock = make()
    started = await limiter.acquire()
    before = clock.now()
    limiter.on_rate_limited(1, started)
    assert await limiter.acquire() >= before + 1


async def test_negative_retry_after_is_treated_as_zero():
    limiter, clock = make()
    started = await limiter.acquire()
    clock.time += 0.1
    limiter.on_rate_limited(-5, started)
    assert limiter.current_rps == pytest.approx(3.5)


async def test_a_waiter_is_not_released_early_when_the_pause_is_extended():
    class ExtendingClock(FakeClock):
        """Delivers a 429 while the waiter sleeps."""

        def __init__(self) -> None:
            super().__init__()
            self.on_sleep: list = []

        async def sleep(self, seconds: float) -> None:
            await super().sleep(seconds)
            if self.on_sleep:
                self.on_sleep.pop()()

    clock = ExtendingClock()
    limiter = AdaptiveRateLimiter(5.0, clock)
    await limiter.acquire()
    deadline = clock.now() + 0.2 + 5
    clock.on_sleep.append(lambda: limiter.on_rate_limited(5, clock.now()))
    granted = await asyncio.wait_for(limiter.acquire(), timeout=1)
    assert granted >= deadline


async def test_spacing_survives_a_429_with_zero_retry_after():
    limiter, _ = make()
    first = await limiter.acquire()
    limiter.on_rate_limited(0, first)
    second = await limiter.acquire()
    assert second - first >= 1 / limiter.current_rps - 1e-9


async def test_spacing_survives_a_pause_ending_before_a_waiters_slot():
    class InterruptingClock(FakeClock):
        """Delivers a 429 `after` seconds into the first sleep."""

        def __init__(self) -> None:
            super().__init__()
            self.interrupt: tuple[float, object] | None = None

        async def sleep(self, seconds: float) -> None:
            if self.interrupt and self.interrupt[0] < seconds:
                after, callback = self.interrupt
                self.interrupt = None
                self.time += after
                callback()  # type: ignore[operator]
                seconds -= after
            self.time += seconds

    clock = InterruptingClock()
    limiter = AdaptiveRateLimiter(0.2, clock)
    first = await limiter.acquire()
    # The waiter reserves the slot at +5 s; a 1 s pause arrives at +1 s.
    clock.interrupt = (1.0, lambda: limiter.on_rate_limited(1, first))
    second = await limiter.acquire()
    third = await limiter.acquire()
    assert second - first >= 1 / limiter.current_rps - 1e-9
    assert third - second >= 1 / limiter.current_rps - 1e-9
