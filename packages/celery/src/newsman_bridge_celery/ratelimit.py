"""A rate limiter shared by every worker and web process, kept in Redis.

    import redis
    from newsman import Newsman
    from newsman_bridge_celery import RedisRateLimiter

    limiter = RedisRateLimiter(redis.Redis.from_url("redis://localhost:6379/0"))
    newsman = Newsman(token, rate_limiter=limiter)

The limiter of the SDK (``InMemoryRateLimiter``) counts the calls of one process. Workers are
many processes, often on several machines: the count has to live where all of them see it.
Needs the ``redis`` package (``pip install newsman-bridge-celery[redis]``).
"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from newsman import ApiErrorCode, RateLimitError, operations
from newsman.rate_limit import SlidingWindow

__all__ = ["RedisRateLimiter"]

# One call is one member of a sorted set, scored with the moment it is sent (Redis's own
# clock, in milliseconds, so the machines need not agree on the time). The script drops what
# left the window, works out how long the new call has to wait for a free place, and books it
# at that moment. All of it is one step for Redis: two workers cannot take the same place.
_BOOK = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local window = tonumber(ARGV[1])
local allowed = tonumber(ARGV[2])
local max_wait = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
local wait = 0
if count >= allowed then
    local oldest = redis.call('ZRANGE', KEYS[1], count - allowed, count - allowed, 'WITHSCORES')
    wait = tonumber(oldest[2]) + window - now
    if wait < 0 then wait = 0 end
    if wait > max_wait then return -wait end
end
redis.call('ZADD', KEYS[1], now + wait, ARGV[4])
redis.call('PEXPIRE', KEYS[1], window + wait + 1000)
return wait
"""


class RedisRateLimiter:
    """Paces the API calls with a sliding window kept in Redis. Works with both clients.

    :param redis: A ``redis.Redis`` client for the blocking NewsMAN client, or a
        ``redis.asyncio.Redis`` client for the async one
    :param share: The part of every limit these processes may use, above 0 and up to 1
    :param max_wait: The longest wait before one call, in seconds; a longer one raises
        :class:`newsman.RateLimitError`
    :param key_prefix: Put before every Redis key. Give each NewsMAN account its own when
        several accounts share one Redis.
    """

    def __init__(
        self,
        redis: Any,
        *,
        share: float = 1.0,
        max_wait: float = 120.0,
        key_prefix: str = "newsman:rate:",
        _sleep: Callable[[float], None] | None = None,
        _async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._window = SlidingWindow(share, max_wait)
        self._prefix = key_prefix
        self._script = redis.register_script(_BOOK)
        self._sleep = _sleep or time.sleep
        self._async_sleep = _async_sleep or asyncio.sleep

    def acquire(self, operation: str) -> None:
        limit = operations.rate_limit(operation)
        if limit is None:
            return
        wait = self._seconds(limit, operation, self._script(**self._call(limit)))
        if wait > 0:
            self._sleep(wait)

    async def acquire_async(self, operation: str) -> None:
        limit = operations.rate_limit(operation)
        if limit is None:
            return
        wait = self._seconds(limit, operation, await self._script(**self._call(limit)))
        if wait > 0:
            await self._async_sleep(wait)

    def _call(self, limit: operations.OperationRateLimit) -> dict[str, list[Any]]:
        return {
            "keys": [f"{self._prefix}{limit.bucket}"],
            "args": [
                limit.seconds * 1000,
                self._window.allowed(limit),
                math.ceil(self._window.max_wait * 1000),
                uuid.uuid4().hex,
            ],
        }

    def _seconds(self, limit: operations.OperationRateLimit, operation: str, answer: Any) -> float:
        milliseconds = int(answer)
        if milliseconds >= 0:
            return milliseconds / 1000
        who = "the account" if limit.bucket == "account" else operation
        raise RateLimitError(
            f"Client-side rate limit: {who} allows {self._window.allowed(limit)} calls per "
            f"{limit.seconds} seconds here; the next call is possible in "
            f"{math.ceil(-milliseconds / 1000)} seconds.",
            ApiErrorCode.RATE_LIMIT,
            operation,
            0,
        )
