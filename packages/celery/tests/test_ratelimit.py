"""The limiter is a script that runs inside Redis, so these tests need a real Redis:

    docker run -d --rm -p 127.0.0.1:6390:6379 redis:alpine
    NEWSMAN_TEST_REDIS_URL=redis://127.0.0.1:6390/0 uv run pytest packages/celery/tests

Without the variable they are skipped. Every test uses keys of its own and removes them.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from newsman import RateLimitError, operations
from newsman.testing import MockApi

from newsman_bridge_celery import RedisRateLimiter

URL = os.environ.get("NEWSMAN_TEST_REDIS_URL", "")
pytestmark = pytest.mark.skipif(URL == "", reason="NEWSMAN_TEST_REDIS_URL is not set")


def limited_operation() -> tuple[str, operations.OperationRateLimit]:
    """An operation with a small limit of its own."""
    for operation in operations.ids():
        limit = operations.rate_limit(operation)
        if limit is not None and limit.bucket != "account" and limit.calls <= 20:
            return operation, limit
    raise AssertionError("The API description has no operation with a small limit of its own.")


class Waits:
    def __init__(self) -> None:
        self.seconds: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.seconds.append(seconds)

    async def async_sleep(self, seconds: float) -> None:
        self.seconds.append(seconds)


@pytest.fixture
def prefix() -> Iterator[str]:
    import redis

    name = f"newsman:test:{uuid.uuid4().hex}:"
    yield name
    client = redis.Redis.from_url(URL)
    for key in client.scan_iter(f"{name}*"):
        client.delete(key)
    client.close()


def limiter(prefix: str, waits: Waits, **options: Any) -> RedisRateLimiter:
    import redis

    return RedisRateLimiter(
        redis.Redis.from_url(URL),
        key_prefix=prefix,
        _sleep=waits.sleep,
        _async_sleep=waits.async_sleep,
        **options,
    )


def test_calls_inside_the_limit_do_not_wait(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    pace = limiter(prefix, waits)

    for _ in range(limit.calls):
        pace.acquire(operation)

    assert waits.seconds == []


def test_the_call_over_the_limit_waits_until_the_oldest_call_leaves_the_window(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    pace = limiter(prefix, waits)
    for _ in range(limit.calls):
        pace.acquire(operation)

    pace.acquire(operation)
    pace.acquire(operation)

    assert len(waits.seconds) == 2
    assert limit.seconds - 2 < waits.seconds[0] <= limit.seconds
    # The second one is booked behind the second oldest call: about the same wait, not double.
    assert limit.seconds - 2 < waits.seconds[1] <= limit.seconds


def test_the_place_after_a_full_window_is_booked_one_window_later(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    pace = limiter(prefix, waits, max_wait=1000)
    for _ in range(limit.calls * 2):
        pace.acquire(operation)

    pace.acquire(operation)

    assert limit.seconds * 2 - 2 < waits.seconds[-1] <= limit.seconds * 2


def test_two_limiters_share_the_count_through_redis(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    first, second = limiter(prefix, waits), limiter(prefix, waits)
    for _ in range(limit.calls):
        first.acquire(operation)

    second.acquire(operation)

    assert len(waits.seconds) == 1


def test_accounts_with_their_own_prefix_do_not_share_the_count(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    first, second = limiter(prefix + "1:", waits), limiter(prefix + "2:", waits)
    for _ in range(limit.calls):
        first.acquire(operation)

    second.acquire(operation)

    assert waits.seconds == []


def test_a_wait_longer_than_accepted_raises_and_books_nothing(prefix: str) -> None:
    import redis

    operation, limit = limited_operation()
    waits = Waits()
    pace = limiter(prefix, waits, max_wait=1.0)
    for _ in range(limit.calls):
        pace.acquire(operation)

    with pytest.raises(RateLimitError, match="Client-side rate limit") as raised:
        pace.acquire(operation)

    assert raised.value.is_client_side
    assert waits.seconds == []
    assert redis.Redis.from_url(URL).zcard(f"{prefix}{limit.bucket}") == limit.calls


def test_a_share_lowers_the_limit(prefix: str) -> None:
    operation, limit = limited_operation()
    waits = Waits()
    pace = limiter(prefix, waits, share=0.5)
    for _ in range(max(1, limit.calls // 2)):
        pace.acquire(operation)
    assert waits.seconds == []

    pace.acquire(operation)

    assert len(waits.seconds) == 1


def test_an_operation_without_a_limit_touches_nothing(prefix: str) -> None:
    import redis

    waits = Waits()
    exempt = next(op for op in operations.ids() if operations.rate_limit(op) is None)

    limiter(prefix, waits).acquire(exempt)

    assert waits.seconds == []
    assert list(redis.Redis.from_url(URL).scan_iter(f"{prefix}*")) == []


def test_the_keys_expire_by_themselves(prefix: str) -> None:
    import redis

    operation, limit = limited_operation()
    limiter(prefix, Waits()).acquire(operation)

    ttl = redis.Redis.from_url(URL).pttl(f"{prefix}{limit.bucket}")

    assert 0 < ttl <= limit.seconds * 1000 + 1000


def test_the_async_side_books_in_the_same_window(prefix: str) -> None:
    import redis.asyncio

    operation, limit = limited_operation()
    waits = Waits()

    async def work() -> None:
        client = redis.asyncio.Redis.from_url(URL)
        pace = RedisRateLimiter(
            client, key_prefix=prefix, _sleep=waits.sleep, _async_sleep=waits.async_sleep
        )
        for _ in range(limit.calls):
            await pace.acquire_async(operation)
        assert waits.seconds == []
        await pace.acquire_async(operation)
        await client.aclose()

    asyncio.run(work())
    assert len(waits.seconds) == 1

    limiter(prefix, waits).acquire(operation)
    assert len(waits.seconds) == 2


def test_the_client_calls_the_limiter_before_every_call(prefix: str) -> None:
    waits = Waits()
    api = MockApi().reply([]).reply([])
    newsman = api.client(rate_limiter=limiter(prefix, waits))

    newsman.list.all()
    newsman.list.all()

    limit = operations.rate_limit("list.all")
    assert limit is not None
    import redis

    assert redis.Redis.from_url(URL).zcard(f"{prefix}{limit.bucket}") == 2
