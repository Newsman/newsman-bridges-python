from __future__ import annotations

import asyncio

import pytest
from django.core.cache import cache
from newsman import RateLimitError, operations

from newsman_bridge_django.ratelimit import CacheRateLimiter


class Clock:
    """Time that moves only when the limiter waits."""

    def __init__(self, now: float = 6000.0) -> None:
        self.now = now
        self.waits: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    async def async_sleep(self, seconds: float) -> None:
        self.sleep(seconds)


def limited_operation() -> tuple[str, operations.OperationRateLimit]:
    """An operation with a small limit of its own."""
    for operation in operations.ids():
        limit = operations.rate_limit(operation)
        if limit is not None and limit.bucket != "account" and limit.calls <= 20:
            return operation, limit
    raise AssertionError("The API description has no operation with a small limit of its own.")


def limiter(clock: Clock, **options: object) -> CacheRateLimiter:
    return CacheRateLimiter(
        _now=clock.time,
        _sleep=clock.sleep,
        _async_sleep=clock.async_sleep,
        **options,  # type: ignore[arg-type]
    )


def test_calls_inside_the_limit_do_not_wait() -> None:
    operation, limit = limited_operation()
    clock = Clock()
    pace = limiter(clock)

    for _ in range(limit.calls):
        pace.acquire(operation)

    assert clock.waits == []


def test_the_call_over_the_limit_waits_for_the_next_window() -> None:
    operation, limit = limited_operation()
    clock = Clock(now=float(limit.seconds) * 100)  # the start of a window
    pace = limiter(clock)
    for _ in range(limit.calls):
        pace.acquire(operation)

    pace.acquire(operation)

    # The window was full, so the wait runs into the next one, where the full window before
    # still weighs: the call goes out when enough of it has left the last limit.seconds.
    assert clock.waits != []
    assert sum(clock.waits) > limit.seconds
    assert sum(clock.waits) <= limit.seconds * 2


def test_two_limiters_share_the_count_through_the_cache() -> None:
    operation, limit = limited_operation()
    clock = Clock()
    first, second = limiter(clock), limiter(clock)
    for _ in range(limit.calls):
        first.acquire(operation)

    second.acquire(operation)

    assert clock.waits != []


def test_accounts_with_their_own_prefix_do_not_share_the_count() -> None:
    operation, limit = limited_operation()
    clock = Clock()
    first = limiter(clock, key_prefix="newsman:rate:1:")
    second = limiter(clock, key_prefix="newsman:rate:2:")
    for _ in range(limit.calls):
        first.acquire(operation)

    second.acquire(operation)

    assert clock.waits == []


def test_a_wait_longer_than_accepted_raises_and_does_not_count_the_call() -> None:
    operation, limit = limited_operation()
    clock = Clock(now=float(limit.seconds) * 100)
    pace = limiter(clock, max_wait=1.0)
    for _ in range(limit.calls):
        pace.acquire(operation)

    with pytest.raises(RateLimitError, match="Client-side rate limit") as raised:
        pace.acquire(operation)

    assert raised.value.is_client_side
    assert clock.waits == []
    key = f"newsman:rate:{limit.bucket}:{limit.seconds}:100"
    assert cache.get(key) == limit.calls


def test_a_share_lowers_the_limit() -> None:
    operation, limit = limited_operation()
    clock = Clock()
    pace = limiter(clock, share=0.5)
    allowed = max(1, limit.calls // 2)
    for _ in range(allowed):
        pace.acquire(operation)
    assert clock.waits == []

    pace.acquire(operation)

    assert clock.waits != []


def test_the_calls_of_the_window_before_weigh_less_as_time_passes() -> None:
    operation, limit = limited_operation()
    seconds = float(limit.seconds)
    clock = Clock(now=seconds * 100)
    pace = limiter(clock)
    for _ in range(limit.calls):
        pace.acquire(operation)

    # Half a window later, half of the calls before still count: half of the limit is free.
    clock.now = seconds * 101 + seconds / 2
    for _ in range(limit.calls // 2):
        pace.acquire(operation)
    assert clock.waits == []

    pace.acquire(operation)
    assert clock.waits != []


def test_an_operation_without_a_limit_touches_nothing() -> None:
    clock = Clock()
    exempt = next(op for op in operations.ids() if operations.rate_limit(op) is None)

    limiter(clock).acquire(exempt)

    assert clock.waits == []


def test_a_counter_that_vanished_is_started_again() -> None:
    operation, _limit = limited_operation()
    clock = Clock()
    pace = limiter(clock)
    pace.acquire(operation)
    cache.clear()

    pace.acquire(operation)

    assert clock.waits == []


def test_the_async_side_counts_in_the_same_cache() -> None:
    operation, limit = limited_operation()
    clock = Clock()
    pace = limiter(clock)

    async def work() -> None:
        for _ in range(limit.calls):
            await pace.acquire_async(operation)

    asyncio.run(work())
    assert clock.waits == []

    pace.acquire(operation)
    assert clock.waits != []

    clock.waits.clear()
    asyncio.run(pace.acquire_async(operation))
    assert clock.waits != []
