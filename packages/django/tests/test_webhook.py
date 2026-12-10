from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from newsman.webhook import WebhookEvent

from newsman_bridge_django.signals import webhook_received

from .conftest import SECRET

EVENTS = [
    {"type": "unsub", "data": {"email": "john@example.org", "list_id": 1000}},
    {"type": "subscribe", "data": {"email": "ana@example.org"}},
]


@pytest.fixture
def received() -> Iterator[list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def listener(sender: Any, event: WebhookEvent, request: Any, **_: Any) -> None:
        calls.append({"sender": sender, "event": event, "path": request.path})

    webhook_received.connect(listener)
    yield calls
    webhook_received.disconnect(listener)


def post(secret: str = SECRET, **form: str) -> Any:
    return Client(enforce_csrf_checks=True).post(f"/newsman/webhook/{secret}", form)


def test_the_url_has_a_name() -> None:
    assert reverse("newsman:webhook", args=[SECRET]) == f"/newsman/webhook/{SECRET}"


def test_every_event_is_sent_as_a_signal(received: list[dict[str, Any]]) -> None:
    response = post(newsman_events=json.dumps(EVENTS))

    assert response.status_code == 200
    assert response.json() == {"received": 2}
    assert [call["event"].type for call in received] == ["unsub", "subscribe"]
    assert received[0]["event"].email == "john@example.org"
    assert received[0]["event"].should_stop_sending is True
    assert received[0]["sender"] is WebhookEvent
    assert received[0]["path"] == f"/newsman/webhook/{SECRET}"


def test_a_form_posted_the_way_newsman_posts_it_is_read(received: list[dict[str, Any]]) -> None:
    response = Client().post(
        f"/newsman/webhook/{SECRET}",
        urlencode({"newsman_events": json.dumps(EVENTS)}),
        content_type="application/x-www-form-urlencoded",
    )

    assert response.json() == {"received": 2}
    assert received[1]["event"].email == "ana@example.org"


def test_a_json_body_is_read_too(received: list[dict[str, Any]]) -> None:
    response = Client().post(
        f"/newsman/webhook/{SECRET}", json.dumps(EVENTS), content_type="application/json"
    )

    assert response.json() == {"received": 2}
    assert len(received) == 2


def test_a_wrong_secret_is_answered_404_and_nothing_is_sent(
    received: list[dict[str, Any]],
) -> None:
    response = post("wrong", newsman_events=json.dumps(EVENTS))

    assert response.status_code == 404
    assert received == []


@pytest.mark.parametrize("secret", [None, "", 12345])
def test_without_a_secret_in_the_setting_everything_is_answered_404(
    secret: object, received: list[dict[str, Any]]
) -> None:
    with override_settings(NEWSMAN={"TOKEN": "1-testkey", "WEBHOOK_SECRET": secret}):
        response = post(str(secret), newsman_events=json.dumps(EVENTS))

    assert response.status_code == 404
    assert received == []


@pytest.mark.parametrize("value", ["not JSON", "12", '"text"'])
def test_events_that_cannot_be_read_are_answered_400(
    value: str, received: list[dict[str, Any]]
) -> None:
    response = post(newsman_events=value)

    assert response.status_code == 400
    assert response.json() == {"error": "The events cannot be read"}
    assert received == []


def test_a_call_without_events_is_answered_with_zero(received: list[dict[str, Any]]) -> None:
    response = post(other="x")

    assert response.status_code == 200
    assert response.json() == {"received": 0}
    assert received == []


def test_only_post_is_accepted() -> None:
    assert Client().get(f"/newsman/webhook/{SECRET}").status_code == 405


def test_an_error_in_a_listener_is_not_hidden() -> None:
    def broken(**_: Any) -> None:
        raise RuntimeError("the listener failed")

    webhook_received.connect(broken)
    try:
        with pytest.raises(RuntimeError, match="the listener failed"):
            post(newsman_events=json.dumps(EVENTS))
    finally:
        webhook_received.disconnect(broken)
