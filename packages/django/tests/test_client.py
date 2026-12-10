from __future__ import annotations

import asyncio
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from newsman import InMemoryRateLimiter
from newsman.testing import MockApi

import newsman_bridge_django
from newsman_bridge_django import client_options, get_async_client, get_client
from newsman_bridge_django.ratelimit import CacheRateLimiter

BASE = {"TOKEN": "1-testkey", "TRANSPORT": "newsman_bridge_django_test_helpers.mock_transport"}


def test_the_client_is_made_from_the_setting_and_calls_the_api(api: MockApi) -> None:
    api.reply([{"list_id": 1000, "list_name": "Shop", "list_type": "newsletter"}])

    lists = get_client().list.all()

    assert lists[0]["list_name"] == "Shop"
    request = api.last_request
    assert request is not None
    assert request.operation == "list.all"
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert (
        f"newsman-bridge-django/{newsman_bridge_django.__version__}"
        in (request.headers["user-agent"])
    )


def test_the_client_is_one_for_the_process() -> None:
    assert get_client() is get_client()


def test_a_changed_setting_gives_a_new_client(api: MockApi) -> None:
    before = get_client()
    with override_settings(NEWSMAN={**BASE, "TOKEN": "2-otherkey"}):
        changed = get_client()
        api.reply([])
        changed.list.all()
        assert changed is not before
        assert api.last_request is not None
        assert api.last_request.headers["authorization"] == "Bearer 2-otherkey"
    assert get_client() is not changed


def test_the_user_id_and_the_api_key_can_be_given_apart(api: MockApi) -> None:
    with override_settings(NEWSMAN={**BASE, "TOKEN": None, "USER_ID": 7, "API_KEY": "abc"}):
        api.reply([])
        get_client().list.all()
    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-abc"


@pytest.mark.parametrize("setting", [{}, {"TOKEN": ""}, {"USER_ID": 7}, {"API_KEY": "abc"}])
def test_a_setting_without_an_account_is_refused(setting: dict[str, Any]) -> None:
    with override_settings(NEWSMAN=setting), pytest.raises(ImproperlyConfigured, match="TOKEN"):
        get_client()


def test_no_setting_at_all_is_refused() -> None:
    from django.conf import settings

    with override_settings():
        del settings.NEWSMAN
        with pytest.raises(ImproperlyConfigured, match="TOKEN"):
            get_client()


def test_an_unknown_key_is_named() -> None:
    with (
        override_settings(NEWSMAN={**BASE, "LISTID": 1}),
        pytest.raises(ImproperlyConfigured, match="unknown keys: LISTID"),
    ):
        get_client()


def test_a_setting_that_is_not_a_dict_is_refused() -> None:
    with (
        override_settings(NEWSMAN="1-testkey"),
        pytest.raises(ImproperlyConfigured, match="must be a dict"),
    ):
        get_client()


def test_the_call_settings_reach_the_client() -> None:
    setting = {
        **BASE,
        "ENDPOINT": "https://api.example.org/v2/",
        "TIMEOUT": 7,
        "MAX_RETRIES": 0,
        "RETRY_DELAY": 0.1,
        "WAIT_ON_RATE_LIMIT": True,
        "TEXT_PROTECTION": False,
    }
    with override_settings(NEWSMAN=setting):
        options = client_options()

    assert options["endpoint"] == "https://api.example.org/v2/"
    assert options["timeout"] == 7
    assert options["max_retries"] == 0
    assert options["retry_delay"] == 0.1
    assert options["wait_on_rate_limit"] is True
    assert options["text_protection"] is False


def test_the_transport_can_be_an_object(api: MockApi) -> None:
    other = MockApi().reply([{"list_id": 5}])
    with override_settings(NEWSMAN={**BASE, "TRANSPORT": other}):
        assert get_client().list.all() == [{"list_id": 5}]
    assert api.requests == []


def test_the_rate_limiter_is_none_cache_an_object_or_a_path() -> None:
    assert "rate_limiter" not in client_options()
    with override_settings(NEWSMAN={**BASE, "RATE_LIMITER": "cache"}):
        limiter = client_options()["rate_limiter"]
        assert isinstance(limiter, CacheRateLimiter)
        assert limiter._prefix == "newsman:rate:1:"
    own = InMemoryRateLimiter()
    with override_settings(NEWSMAN={**BASE, "RATE_LIMITER": own}):
        assert client_options()["rate_limiter"] is own
    with override_settings(NEWSMAN={**BASE, "RATE_LIMITER": "newsman.InMemoryRateLimiter"}):
        assert isinstance(client_options()["rate_limiter"], InMemoryRateLimiter)


def test_the_async_client_is_new_each_time_and_calls_the_api(api: MockApi) -> None:
    api.reply([{"list_id": 1000}])

    async def work() -> Any:
        async with get_async_client() as newsman:
            return await newsman.list.all()

    assert asyncio.run(work()) == [{"list_id": 1000}]
    assert get_async_client() is not get_async_client()
    assert api.last_request is not None
    assert api.last_request.operation == "list.all"
