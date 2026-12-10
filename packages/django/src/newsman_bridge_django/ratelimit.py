"""A rate limiter shared by every process of the project, kept in Django's cache.

    NEWSMAN = {..., "RATE_LIMITER": "cache"}

The limiter of the SDK (``InMemoryRateLimiter``) counts the calls of one process. A Django
project usually runs several (web workers, a task queue), so the count has to live where all of
them see it. Use a cache that counts atomically: Redis or Memcached. The database cache, the
file cache and the local-memory cache do not (two processes can count the same call once), so
with them the limit can be passed.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

from django.core.cache import caches
from newsman import ApiErrorCode, RateLimitError, operations
from newsman.rate_limit import SlidingWindow

__all__ = ["CacheRateLimiter"]


class CacheRateLimiter:
    """Paces the API calls with counters in a Django cache. Works with both clients.

    The time is cut into windows as long as the limit's own (60 seconds for the account). The
    calls of the current window are counted, and the count of the window before is weighed by
    how much of it still lies inside the last 60 seconds: an estimate of the calls of the last
    60 seconds that needs two counters only.

    :param cache: The alias of the cache in ``CACHES``
    :param share: The part of every limit this project may use, above 0 and up to 1
    :param max_wait: The longest wait before one call, in seconds; a longer one raises
        :class:`newsman.RateLimitError`
    :param key_prefix: Put before every cache key. Give each NewsMAN account its own when
        several accounts share one cache.
    """

    def __init__(
        self,
        cache: str = "default",
        *,
        share: float = 1.0,
        max_wait: float = 120.0,
        key_prefix: str = "newsman:rate:",
        _now: Callable[[], float] | None = None,
        _sleep: Callable[[float], None] | None = None,
        _async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._alias = cache
        self._window = SlidingWindow(share, max_wait)
        self._prefix = key_prefix
        self._now = _now or time.time
        self._sleep = _sleep or time.sleep
        self._async_sleep = _async_sleep or asyncio.sleep

    def acquire(self, operation: str) -> None:
        limit = operations.rate_limit(operation)
        if limit is None:
            return
        cache = caches[self._alias]
        waited = 0.0
        while True:
            now = self._now()
            current, previous = self._keys(limit, now)
            cache.add(current, 0, timeout=limit.seconds * 2 + 5)
            try:
                count = cache.incr(current)
            except ValueError:
                # The counter went away between the two calls (it expired, or was evicted).
                cache.add(current, 0, timeout=limit.seconds * 2 + 5)
                count = cache.incr(current)
            wait = self._wait(limit, now, count, _number(cache.get(previous, 0)))
            if wait == 0:
                return
            cache.decr(current)
            self._check(limit, operation, waited + wait)
            self._sleep(wait)
            waited += wait

    async def acquire_async(self, operation: str) -> None:
        limit = operations.rate_limit(operation)
        if limit is None:
            return
        cache = caches[self._alias]
        waited = 0.0
        while True:
            now = self._now()
            current, previous = self._keys(limit, now)
            await cache.aadd(current, 0, timeout=limit.seconds * 2 + 5)
            try:
                count = await cache.aincr(current)
            except ValueError:
                await cache.aadd(current, 0, timeout=limit.seconds * 2 + 5)
                count = await cache.aincr(current)
            wait = self._wait(limit, now, count, _number(await cache.aget(previous, 0)))
            if wait == 0:
                return
            await cache.adecr(current)
            self._check(limit, operation, waited + wait)
            await self._async_sleep(wait)
            waited += wait

    def _keys(self, limit: operations.OperationRateLimit, now: float) -> tuple[str, str]:
        index = math.floor(now / limit.seconds)
        base = f"{self._prefix}{limit.bucket}:{limit.seconds}:"

        return f"{base}{index}", f"{base}{index - 1}"

    def _wait(
        self, limit: operations.OperationRateLimit, now: float, count: int, previous: int
    ) -> float:
        """How long to wait before the call that made the counter ``count``; 0 to send it now."""
        allowed = self._window.allowed(limit)
        seconds = float(limit.seconds)
        into = now % seconds
        if previous * (1 - into / seconds) + count <= allowed:
            return 0.0
        to_next_window = seconds - into
        if count > allowed or previous <= 0:
            # The current window is full by itself: nothing fits before it ends.
            return to_next_window + 0.01
        # The weight of the window before falls as the time passes: wait until the call fits.
        fits_at = seconds * (1 - (allowed - count) / previous)

        return min(max(fits_at - into, 0.0), to_next_window) + 0.01

    def _check(self, limit: operations.OperationRateLimit, operation: str, wait: float) -> None:
        if wait <= self._window.max_wait:
            return
        who = "the account" if limit.bucket == "account" else operation
        raise RateLimitError(
            f"Client-side rate limit: {who} allows {self._window.allowed(limit)} calls per "
            f"{limit.seconds} seconds here; the next call is possible in {math.ceil(wait)} "
            "seconds.",
            ApiErrorCode.RATE_LIMIT,
            operation,
            0,
        )


def _number(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
