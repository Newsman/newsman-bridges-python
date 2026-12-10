from __future__ import annotations

import datetime
import hashlib
import hmac
import json
from typing import Any

import pytest
from newsman import ApiError, InvalidArgumentError
from newsman.testing import MockApi

import newsman_bridge_saleor.webhook as webhook_module
from newsman_bridge_saleor import InvalidSignatureError, SaleorWebhook, WebhookResult

from .helpers import fixture, jwk, saleor_jwks, sign

LIST_ID = 1000
SALEOR_URL = "https://shop.example.org/graphql/"


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def receiver(api: MockApi, **options: Any) -> SaleorWebhook:
    settings: dict[str, Any] = {"jwks": saleor_jwks(), **options}

    return SaleorWebhook(api.client(), LIST_ID, **settings)


def signed(event: str, payload: Any) -> tuple[dict[str, str], bytes]:
    """A webhook signed with the key of the tests."""
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    return {"Saleor-Event": event, "Saleor-Signature": sign(body)}, body


def test_an_order_webhook_is_checked_and_saved_in_newsman(api: MockApi) -> None:
    api.reply("c10d5a90-29f8-11f1-ac4b-d5fb97ed43e7")
    headers, body = fixture("order_created_guest")

    result = receiver(api).handle(headers, body)

    assert result.event == "order_created"
    assert result.saved == "order"
    assert result.answer == "c10d5a90-29f8-11f1-ac4b-d5fb97ed43e7"
    assert result.reason == ""
    assert result.data is not None
    assert result.data["order_no"] == "21"

    assert len(api.requests) == 1
    request = api.requests[0]
    assert request.operation == "remarketing.saveOrder"
    assert request.params["list_id"] == LIST_ID
    assert request.params["order_details"] == {
        "order_no": "21",
        "email": "sdk-saleor-1@newsman.dev",
        "firstname": "Ana",
        "lastname": "Trial",
        "phone": "+40712345678",
        "status": "unfulfilled",
        "created_at": "2026-12-08 23:05:29",
        "discount": "2.87",
        "discount_code": "VCO9KV98LC",
        "shipping": "27.19",
        "fees": 0,
        "total": "70.29",
        "currency": "USD",
    }
    assert request.params["order_products"] == [
        {"id": "UHJvZHVjdDoxMzQ=", "quantity": 2, "price": "20.0", "variation_code": "328223580"},
        {
            "id": "UHJvZHVjdDoxNTI=",
            "quantity": 3,
            "price": "1.99",
            "variation_code": "UHJvZHVjdFZhcmlhbnQ6Mzg0",
        },
    ]


def test_every_order_event_saves_the_order(api: MockApi) -> None:
    api.always(lambda request: "purchase-id")
    body = fixture("order_fully_paid")[1]
    webhook = receiver(api, jwks={"keys": [jwk()]})

    for event in ("order_created", "order_fully_paid", "order_updated"):
        result = webhook.handle({"Saleor-Event": event, "Saleor-Signature": sign(body)}, body)

        assert (result.event, result.saved) == (event, "order")
    assert [request.operation for request in api.requests] == ["remarketing.saveOrder"] * 3


@pytest.mark.parametrize("name", ["customer_created", "customer_updated"])
def test_a_customer_webhook_is_saved_as_a_subscriber(api: MockApi, name: str) -> None:
    api.reply_error(121, "Could not load subscriber").reply(657218158)
    headers, body = fixture(name)

    user = json.loads(body)["user"]
    subscriber = {
        "email": user["email"],
        "firstname": user["firstName"],
        "lastname": user["lastName"],
    }

    result = receiver(api).handle(headers, body)

    assert result == WebhookResult(
        event=name, saved="subscriber", data=subscriber, answer=657218158
    )
    lookup, request = api.requests
    assert lookup.operation == "subscriber.getByEmail"
    assert lookup.params["email"] == subscriber["email"]
    assert request.operation == "subscriber.saveSubscribe"
    assert request.params["list_id"] == LIST_ID
    assert request.params["email"] == subscriber["email"]
    assert request.params["ip"] == "0.0.0.0"


@pytest.mark.parametrize("status", ["unsubscribed", "bounced", "spam", "inactivated"])
def test_an_address_newsman_has_as_unsubscribed_is_not_subscribed_again(
    api: MockApi, status: str
) -> None:
    api.reply({"email": "sdk-saleor-2@newsman.dev", "status": status})
    headers, body = fixture("customer_updated")

    result = receiver(api).handle(headers, body)

    assert result.saved == ""
    assert result.reason == f"NewsMAN has the address as {status}: it is not subscribed again."
    assert [request.operation for request in api.requests] == ["subscriber.getByEmail"]


def test_an_address_already_subscribed_is_saved_again_for_its_names(api: MockApi) -> None:
    api.reply({"email": "sdk-saleor-2@newsman.dev", "status": "subscribed"}).reply(7)
    headers, body = fixture("customer_updated")

    assert receiver(api).handle(headers, body).saved == "subscriber"
    assert api.requests[1].operation == "subscriber.saveSubscribe"


def test_with_resubscribe_every_customer_is_saved_without_a_lookup(api: MockApi) -> None:
    api.reply(7)
    headers, body = fixture("customer_updated")

    assert receiver(api, resubscribe=True).handle(headers, body).saved == "subscriber"
    assert [request.operation for request in api.requests] == ["subscriber.saveSubscribe"]


def test_an_error_of_the_lookup_other_than_not_on_the_list_is_raised(api: MockApi) -> None:
    api.reply_error(101, "Not allowed for list_id = 1000")
    headers, body = fixture("customer_updated")

    with pytest.raises(ApiError):
        receiver(api).handle(headers, body)
    assert len(api.requests) == 1


def test_the_ip_saved_with_a_subscriber_can_be_set(api: MockApi) -> None:
    api.reply(1)
    headers, body = fixture("customer_updated")

    receiver(api, ip="203.0.113.7", resubscribe=True).handle(headers, body)

    assert api.requests[0].params["ip"] == "203.0.113.7"
    assert api.requests[0].params["firstname"] == "Ioana"
    assert api.requests[0].params["lastname"] == "Trial"


def test_a_changed_body_is_refused_and_nothing_is_sent_to_newsman(api: MockApi) -> None:
    headers, body = fixture("order_created_guest")

    with pytest.raises(InvalidSignatureError, match="not signed by Saleor"):
        receiver(api).handle(headers, body.replace(b"70.29", b"0.29"))

    assert api.requests == []


@pytest.mark.parametrize("signature", [None, "", "abc", "a..b"])
def test_a_missing_or_broken_signature_is_refused(api: MockApi, signature: str | None) -> None:
    body = fixture("customer_created")[1]
    headers = {"Saleor-Event": "customer_created"}
    if signature is not None:
        headers["Saleor-Signature"] = signature

    with pytest.raises(InvalidSignatureError):
        receiver(api).handle(headers, body)

    assert api.requests == []


def test_a_body_that_is_not_bytes_is_refused(api: MockApi) -> None:
    headers, body = fixture("customer_created")

    with pytest.raises(InvalidSignatureError):
        receiver(api).handle(headers, body.decode())  # type: ignore[arg-type]


def test_header_names_are_read_in_any_letter_case(api: MockApi) -> None:
    api.always(lambda request: 1)
    headers, body = fixture("customer_created")
    lower = {
        "saleor-event": headers["Saleor-Event"],
        "SALEOR-SIGNATURE": headers["Saleor-Signature"],
    }

    assert receiver(api).handle(lower, body).saved == "subscriber"


def test_the_old_header_names_are_read_when_the_new_ones_are_missing(api: MockApi) -> None:
    api.always(lambda request: 1)
    headers, body = fixture("customer_created")
    old = {name: value for name, value in headers.items() if name.startswith("X-")}

    assert receiver(api).handle(old, body).saved == "subscriber"


def test_an_event_without_a_mapper_is_left_alone(api: MockApi) -> None:
    headers, body = signed("product_updated", {"product": {"id": "UHJvZHVjdDox"}})

    result = receiver(api, jwks={"keys": [jwk()]}).handle(headers, body)

    assert result == WebhookResult(
        event="product_updated", reason="Nothing is saved for the event 'product_updated'."
    )
    assert api.requests == []


def test_an_order_that_cannot_be_sent_is_not_an_error(api: MockApi) -> None:
    order = json.loads(fixture("order_created_guest")[1])["order"]
    order["userEmail"] = None
    headers, body = signed("order_created", {"order": order})

    result = receiver(api, jwks={"keys": [jwk()]}).handle(headers, body)

    assert result.saved == ""
    assert result.data is None
    assert "email of the customer" in result.reason
    assert api.requests == []


def test_a_customer_without_an_email_is_not_saved(api: MockApi) -> None:
    headers, body = signed("customer_updated", {"user": None})

    result = receiver(api, jwks={"keys": [jwk()]}).handle(headers, body)

    assert result == WebhookResult(event="customer_updated", reason="The customer has no email.")
    assert api.requests == []


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"text"', b""])
def test_a_signed_body_that_is_not_a_json_object_is_not_an_error(api: MockApi, body: bytes) -> None:
    headers, body = signed("order_created", body)

    result = receiver(api, jwks={"keys": [jwk()]}).handle(headers, body)

    assert result == WebhookResult(event="order_created", reason="The body is not a JSON object.")


def test_the_options_of_the_order_mapper_are_passed_on(api: MockApi) -> None:
    api.reply("purchase-id")
    headers, body = fixture("order_created_guest")
    bucharest = datetime.timezone(datetime.timedelta(hours=2))

    receiver(api, use_sku=True, tz=bucharest).handle(headers, body)

    params = api.requests[0].params
    assert params["order_details"]["created_at"] == "2026-12-09 01:05:29"
    assert [product["id"] for product in params["order_products"]] == [
        "328223580",
        "UHJvZHVjdFZhcmlhbnQ6Mzg0",
    ]


def test_an_error_of_newsman_is_raised(api: MockApi) -> None:
    api.reply_error(1004, "The list does not exist.")
    headers, body = fixture("customer_created")

    with pytest.raises(ApiError):
        receiver(api).handle(headers, body)


def test_webhooks_made_with_a_secret_key_are_checked_with_it(api: MockApi) -> None:
    api.always(lambda request: 1)
    body = fixture("customer_created")[1]
    headers = {
        "Saleor-Event": "customer_created",
        "Saleor-Signature": hmac.new(b"s3cret", body, hashlib.sha256).hexdigest(),
    }
    webhook = SaleorWebhook(api.client(), LIST_ID, secret_key="s3cret")

    assert webhook.handle(headers, body).saved == "subscriber"
    with pytest.raises(InvalidSignatureError):
        webhook.handle(headers, body + b" ")


class Keys:
    """Stands in for ``fetch_jwks``: answers with the key sets queued, counts the reads."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.addresses: list[str] = []

    def __call__(self, saleor_url: str) -> dict[str, Any]:
        self.addresses.append(saleor_url)

        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def test_the_keys_are_read_from_saleor_once_and_kept(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = Keys(saleor_jwks())
    monkeypatch.setattr(webhook_module, "fetch_jwks", keys)
    api.always(lambda request: 1)
    webhook = SaleorWebhook(api.client(), LIST_ID, saleor_url=SALEOR_URL)

    assert keys.addresses == []  # Nothing is read before the first webhook.
    for name in ("customer_created", "customer_updated", "order_fully_paid"):
        assert webhook.handle(*fixture(name)).saved != ""
    with pytest.raises(InvalidSignatureError):
        webhook.handle(fixture("customer_created")[0], b"{}")

    assert keys.addresses == [SALEOR_URL]


def test_the_keys_are_read_again_when_saleor_signs_with_a_new_key(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = Keys(saleor_jwks(), {"keys": [jwk("new-key")]})
    clock = [1000.0]
    monkeypatch.setattr(webhook_module, "fetch_jwks", keys)
    api.always(lambda request: 1)
    webhook = SaleorWebhook(api.client(), LIST_ID, saleor_url=SALEOR_URL, _now=lambda: clock[0])
    body = fixture("customer_created")[1]
    headers = {"Saleor-Event": "customer_created", "Saleor-Signature": sign(body, kid="new-key")}

    assert webhook.handle(*fixture("customer_updated")).saved == "subscriber"
    clock[0] += 3600
    assert webhook.handle(headers, body).saved == "subscriber"
    assert keys.addresses == [SALEOR_URL, SALEOR_URL]


def test_unknown_keys_do_not_make_the_receiver_read_the_keys_every_time(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = Keys(saleor_jwks())
    clock = [1000.0]
    monkeypatch.setattr(webhook_module, "fetch_jwks", keys)
    webhook = SaleorWebhook(api.client(), LIST_ID, saleor_url=SALEOR_URL, _now=lambda: clock[0])
    body = fixture("customer_created")[1]

    def forged(key_id: str) -> dict[str, str]:
        return {"Saleor-Event": "customer_created", "Saleor-Signature": sign(body, kid=key_id)}

    for key_id in ("forged-1", "forged-2", "forged-3"):
        with pytest.raises(InvalidSignatureError):
            webhook.handle(forged(key_id), body)
    assert keys.addresses == [SALEOR_URL]  # The first read was seconds ago: no second one.

    clock[0] += 61
    with pytest.raises(InvalidSignatureError):
        webhook.handle(forged("forged-4"), body)
    assert keys.addresses == [SALEOR_URL, SALEOR_URL]
    assert api.requests == []


def test_a_wrong_signature_under_a_known_key_does_not_read_the_keys_again(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = Keys(saleor_jwks())
    clock = [1000.0]
    monkeypatch.setattr(webhook_module, "fetch_jwks", keys)
    webhook = SaleorWebhook(api.client(), LIST_ID, saleor_url=SALEOR_URL, _now=lambda: clock[0])
    headers, body = fixture("customer_created")

    for _ in range(2):
        clock[0] += 1000
        with pytest.raises(InvalidSignatureError):
            webhook.handle(headers, body + b" ")

    assert keys.addresses == [SALEOR_URL]


def test_a_saleor_that_cannot_be_reached_is_an_error_not_a_wrong_signature(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(saleor_url: str) -> dict[str, Any]:
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(webhook_module, "fetch_jwks", unreachable)
    webhook = SaleorWebhook(api.client(), LIST_ID, saleor_url=SALEOR_URL)

    with pytest.raises(OSError, match="refused"):
        webhook.handle(*fixture("customer_created"))


def test_something_to_check_the_signature_with_is_required(api: MockApi) -> None:
    with pytest.raises(InvalidArgumentError, match="saleor_url"):
        SaleorWebhook(api.client(), LIST_ID)


def test_the_async_client_is_refused(api: MockApi) -> None:
    with pytest.raises(InvalidArgumentError, match="blocking"):
        SaleorWebhook(api.async_client(), LIST_ID, jwks=saleor_jwks())  # type: ignore[arg-type]
