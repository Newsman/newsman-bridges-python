"""A Django project in memory for the tests: no files, no database tables."""

from __future__ import annotations

import sys
import types
from collections.abc import Iterator
from typing import Any

import django
import pytest
from django.conf import settings
from newsman.testing import MockApi

TOKEN = "1-testkey"
REMARKETING_ID = "12345-1234-000000000000000000000000-0123456789abcdef"
SECRET = "a-long-random-text"
BACKEND = "newsman_bridge_django.mail.EmailBackend"

#: The mock every test client talks to; replaced before each test.
_current: dict[str, MockApi] = {}


def mock_transport() -> MockApi:
    """What NEWSMAN["TRANSPORT"] names: the mock of the running test."""
    return _current["api"]


class _AsyncTransport:
    async def send(self, request: Any, timeout: float) -> Any:
        return _current["api"].send(request, timeout)


def mock_async_transport() -> _AsyncTransport:
    return _AsyncTransport()


def pytest_configure() -> None:
    middleware = ["django.middleware.common.CommonMiddleware"]
    processors = ["django.template.context_processors.request"]
    if django.VERSION >= (6, 0):
        middleware.append("django.middleware.csp.ContentSecurityPolicyMiddleware")
        processors.append("django.template.context_processors.csp")
    helpers = types.ModuleType("newsman_bridge_django_test_helpers")
    helpers.mock_transport = mock_transport  # type: ignore[attr-defined]
    helpers.mock_async_transport = mock_async_transport  # type: ignore[attr-defined]
    sys.modules[helpers.__name__] = helpers

    # Django 6.1 brought MAILERS; before it the backend is named by EMAIL_BACKEND.
    mail: dict[str, Any] = {"EMAIL_BACKEND": BACKEND}
    if django.VERSION >= (6, 1):
        mail = {"MAILERS": {"default": {"BACKEND": BACKEND}}}

    settings.configure(
        **mail,
        SECRET_KEY="not-a-secret",
        ALLOWED_HOSTS=["testserver"],
        INSTALLED_APPS=["newsman_bridge_django"],
        MIDDLEWARE=middleware,
        ROOT_URLCONF="newsman_bridge_django_test_urls",
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "APP_DIRS": True,
                "OPTIONS": {"context_processors": processors},
            }
        ],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        DEFAULT_FROM_EMAIL="shop@example.org",
        NEWSMAN={
            "TOKEN": TOKEN,
            "LIST_ID": 1000,
            "REMARKETING_ID": REMARKETING_ID,
            "WEBHOOK_SECRET": SECRET,
            "TRANSPORT": "newsman_bridge_django_test_helpers.mock_transport",
            "ASYNC_TRANSPORT": "newsman_bridge_django_test_helpers.mock_async_transport",
        },
    )
    django.setup()

    from django.http import HttpResponse
    from django.template import engines
    from django.urls import include, path

    from newsman_bridge_django.tracking import tracking_script

    def page(request: Any) -> HttpResponse:
        template = engines["django"].from_string("{% load newsman %}{% newsman_tracking %}")

        return HttpResponse(template.render({}, request))

    def thanks(request: Any) -> HttpResponse:
        script = tracking_script(request).currency("RON").track("thanks", {"order": "A<1>"})
        template = engines["django"].from_string("{% load newsman %}{% newsman_tracking script %}")

        return HttpResponse(template.render({"script": script}, request))

    urls = types.ModuleType("newsman_bridge_django_test_urls")
    urls.urlpatterns = [  # type: ignore[attr-defined]
        path("newsman/", include("newsman_bridge_django.urls")),
        path("page", page),
        path("thanks", thanks),
    ]
    sys.modules[urls.__name__] = urls


@pytest.fixture(autouse=True)
def api() -> Iterator[MockApi]:
    """The mock in place of the NewsMAN API, and a fresh client and cache for every test."""
    from django.core.cache import cache

    import newsman_bridge_django

    _current["api"] = MockApi()
    newsman_bridge_django._forget_client(setting="NEWSMAN")
    cache.clear()
    yield _current["api"]
    newsman_bridge_django._forget_client(setting="NEWSMAN")
