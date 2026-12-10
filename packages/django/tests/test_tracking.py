from __future__ import annotations

import re

import django
import pytest
from django.core.exceptions import ImproperlyConfigured
from django.template import Context, Template, TemplateSyntaxError
from django.test import Client, RequestFactory, override_settings
from newsman.tracking import TrackingScript

from newsman_bridge_django.tracking import tracking_script

from .conftest import REMARKETING_ID

NO_ID = {"TOKEN": "1-testkey"}
needs_csp = pytest.mark.skipif(django.VERSION < (6, 0), reason="Django 6.0 brought its own CSP")


def test_the_tag_prints_the_loader_and_the_page_view() -> None:
    html = Client().get("/page").content.decode()

    assert html.startswith("<script")
    assert html.endswith("</script>")
    assert f'l.setAttribute("data-site-id", "{REMARKETING_ID}")' in html
    assert '_nzm.run("send", "pageview");' in html


def test_the_tag_prints_a_script_the_view_prepared_with_its_values_encoded() -> None:
    html = Client().get("/thanks").content.decode()

    assert '_nzm.run("set", "currencyCode", "RON");' in html
    assert "A\\u003C1\\u003E" in html
    assert "A<1>" not in html


def test_the_tag_prints_nothing_without_a_remarketing_id() -> None:
    with override_settings(NEWSMAN=NO_ID):
        assert Client().get("/page").content == b""


def test_the_tag_works_without_a_request_in_the_context() -> None:
    html = Template("{% load newsman %}{% newsman_tracking %}").render(Context({}))

    assert REMARKETING_ID in html
    assert "nonce" not in html


def test_the_tag_refuses_what_is_not_a_tracking_script() -> None:
    template = Template("{% load newsman %}{% newsman_tracking script %}")

    with pytest.raises(TemplateSyntaxError, match="TrackingScript"):
        template.render(Context({"script": "<script>alert(1)</script>"}))


def test_the_helper_gives_a_script_for_the_id_of_the_setting() -> None:
    script = tracking_script()

    assert isinstance(script, TrackingScript)
    assert script.remarketing_id == REMARKETING_ID


def test_the_helper_refuses_a_project_without_a_remarketing_id() -> None:
    with (
        override_settings(NEWSMAN=NO_ID),
        pytest.raises(ImproperlyConfigured, match="REMARKETING_ID"),
    ):
        tracking_script()


def test_without_a_policy_the_script_has_no_nonce() -> None:
    request = RequestFactory().get("/page")

    assert "nonce" not in tracking_script(request).render()


def test_the_nonce_of_django_csp_is_used() -> None:
    request = RequestFactory().get("/page")
    request.csp_nonce = "abc123"  # type: ignore[attr-defined]

    assert tracking_script(request).render().startswith('<script nonce="abc123">')


@needs_csp
def test_the_nonce_of_djangos_own_policy_is_on_the_script_and_in_the_header() -> None:
    from django.utils.csp import CSP

    with override_settings(SECURE_CSP={"script-src": [CSP.SELF, CSP.NONCE]}):
        for path in ("/page", "/thanks"):
            response = Client().get(path)
            found = re.match(r'<script nonce="([A-Za-z0-9_-]+)">', response.content.decode())

            assert found is not None, path
            assert f"'nonce-{found.group(1)}'" in response.headers["Content-Security-Policy"]
