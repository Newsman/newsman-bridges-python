"""Reads the ``NEWSMAN`` setting of the project.

# settings.py
NEWSMAN = {
    "TOKEN": os.environ["NEWSMAN_API_TOKEN"],     # or "USER_ID" and "API_KEY"
    "LIST_ID": 1000,                              # the list email is sent through
}
"""

from __future__ import annotations

from typing import Any, Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

__all__ = ["DEFAULTS", "get_setting", "get_settings"]

#: Every key of the ``NEWSMAN`` setting, with the value used when it is left out.
DEFAULTS: Final[dict[str, Any]] = {
    # The account: the token ("<user id>-<API key>"), or the two parts.
    "TOKEN": None,
    "USER_ID": None,
    "API_KEY": None,
    # The list transactional email is sent through, and its SMTP account (optional).
    "LIST_ID": None,
    "ACCOUNT_ID": None,
    # The remarketing id of the list, for the tracking script.
    "REMARKETING_ID": None,
    # A long random text: the webhook URL carries it.
    "WEBHOOK_SECRET": None,
    # How the API is called. None means the default of the SDK.
    "ENDPOINT": None,
    "TIMEOUT": None,
    "MAX_RETRIES": None,
    "RETRY_DELAY": None,
    "WAIT_ON_RATE_LIMIT": False,
    "TEXT_PROTECTION": True,
    # Paces the calls: None, "cache" (the limiter of this package over Django's cache), an
    # object, or the dotted path of a class or a function that gives one.
    "RATE_LIMITER": None,
    # The Django cache the "cache" limiter uses.
    "RATE_LIMITER_CACHE": "default",
    # Sends the calls another way (a fake in tests): an object, or the dotted path of a class
    # or a function that gives one.
    "TRANSPORT": None,
    "ASYNC_TRANSPORT": None,
}


def get_settings() -> dict[str, Any]:
    """The ``NEWSMAN`` setting with the defaults filled in.

    :raises ImproperlyConfigured: When the setting is not a dict, or has a key that is not known
    """
    given = getattr(settings, "NEWSMAN", None)
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise ImproperlyConfigured("The NEWSMAN setting must be a dict.")
    unknown = sorted(str(key) for key in given if key not in DEFAULTS)
    if unknown:
        raise ImproperlyConfigured(
            f"The NEWSMAN setting has unknown keys: {', '.join(unknown)}. "
            f"The keys are: {', '.join(DEFAULTS)}."
        )

    return {**DEFAULTS, **given}


def get_setting(name: str) -> Any:
    """One key of the ``NEWSMAN`` setting."""
    return get_settings()[name]


def resolve(value: Any) -> Any:
    """An object given directly, or made from the dotted path of a class or a function."""
    if isinstance(value, str):
        value = import_string(value)
    if isinstance(value, type) or (callable(value) and not _is_instance_with_methods(value)):
        return value()

    return value


def _is_instance_with_methods(value: object) -> bool:
    # A transport or a limiter object: it is used as it is, even when it is callable too.
    return any(hasattr(value, name) for name in ("send", "acquire", "acquire_async"))
