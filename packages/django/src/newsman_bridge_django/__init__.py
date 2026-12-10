"""NewsMAN for Django.

    from newsman_bridge_django import get_client

    lists = get_client().list.all()

The client is made from the ``NEWSMAN`` setting (see :mod:`newsman_bridge_django.conf`).
"""

from __future__ import annotations

import threading
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from newsman import AsyncNewsman, Newsman

from ._version import __version__
from .conf import get_settings, resolve

__all__ = ["__version__", "client_options", "get_async_client", "get_client"]

_lock = threading.Lock()
_client: Newsman | None = None


def client_options(*, for_async: bool = False) -> dict[str, Any]:
    """What the clients of this project are made with, read from the ``NEWSMAN`` setting.

    :raises ImproperlyConfigured: When the setting has neither a token nor a user id and an API
        key
    """
    conf = get_settings()
    if not conf["TOKEN"] and not (conf["USER_ID"] and conf["API_KEY"]):
        raise ImproperlyConfigured(
            'The NEWSMAN setting needs "TOKEN" (or "USER_ID" and "API_KEY"): '
            "the API key from the NewsMAN account, Settings > API."
        )
    options: dict[str, Any] = {
        "user_agent_suffix": f"newsman-bridge-django/{__version__}",
        "text_protection": bool(conf["TEXT_PROTECTION"]),
        "wait_on_rate_limit": bool(conf["WAIT_ON_RATE_LIMIT"]),
    }
    if conf["TOKEN"]:
        options["token"] = conf["TOKEN"]
    else:
        options["user_id"] = conf["USER_ID"]
        options["api_key"] = conf["API_KEY"]
    for key in ("ENDPOINT", "TIMEOUT", "MAX_RETRIES", "RETRY_DELAY"):
        if conf[key] is not None:
            options[key.lower()] = conf[key]

    limiter = conf["RATE_LIMITER"]
    if limiter == "cache":
        from .ratelimit import CacheRateLimiter

        account = str(conf["TOKEN"] or conf["USER_ID"]).partition("-")[0]
        limiter = CacheRateLimiter(
            conf["RATE_LIMITER_CACHE"], key_prefix=f"newsman:rate:{account}:"
        )
    if limiter is not None:
        options["rate_limiter"] = resolve(limiter)

    transport = conf["ASYNC_TRANSPORT" if for_async else "TRANSPORT"]
    if transport is not None:
        options["transport"] = resolve(transport)

    return options


def get_client() -> Newsman:
    """The NewsMAN client of the project: one for the whole process, safe to share by threads."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = Newsman(**client_options())

    return _client


def get_async_client() -> AsyncNewsman:
    """A new async client. It belongs to the event loop it is used in: close it when done.

    async with get_async_client() as newsman:
        lists = await newsman.list.all()
    """
    return AsyncNewsman(**client_options(for_async=True))


def _forget_client(*, setting: str, **_: Any) -> None:
    global _client
    if setting == "NEWSMAN":
        with _lock:
            old, _client = _client, None
        if old is not None:
            old.close()


# Tests that change the setting (override_settings) get a client made from the new one.
setting_changed.connect(_forget_client)
