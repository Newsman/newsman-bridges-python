"""Receives a webhook of Saleor and saves what it carries in NewsMAN.

    from newsman import Newsman
    from newsman_bridge_saleor import InvalidSignatureError, SaleorWebhook

    webhook = SaleorWebhook(
        Newsman(token), list_id, saleor_url="https://shop.example.org/graphql/"
    )

    # In the view of any web framework:
    try:
        result = webhook.handle(request_headers, request_body)
    except InvalidSignatureError:
        ...  # answer 401
    ...  # answer 200

No web framework is used here: the view gives the headers and the body, and answers.
"""

from __future__ import annotations

import datetime
import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from newsman import ApiError, InvalidArgumentError, Newsman
from newsman.orders import OrderSync

from .mappers import to_order, to_subscriber
from .queries import CUSTOMER_EVENTS, ORDER_EVENTS
from .signature import fetch_jwks, is_signature_valid, signature_key_id

__all__ = ["InvalidSignatureError", "SaleorWebhook", "WebhookResult"]

#: Seconds between two reads of the key set made because of a signature with an unknown key.
_REFRESH_SECONDS: Final = 60.0
#: The code of ``subscriber.getByEmail`` for an address that is not on the list.
_NOT_ON_THE_LIST: Final = 121


class InvalidSignatureError(Exception):
    """The request is not signed by the Saleor instance the receiver was made for."""


@dataclass(frozen=True)
class WebhookResult:
    """What :meth:`SaleorWebhook.handle` did with one webhook."""

    #: The event, as the ``Saleor-Event`` header names it: "order_created".
    event: str
    #: What was saved in NewsMAN: "order", "subscriber", or "" when nothing was.
    saved: str = ""
    #: What was sent to NewsMAN: the order or the subscriber; None when nothing was.
    data: Mapping[str, Any] | None = None
    #: What NewsMAN answered: for an order the id of the purchase ("already_saved" for an
    #: order received again within the hour), for a subscriber its id.
    answer: Any = None
    #: Why nothing was saved; "" when something was.
    reason: str = ""


class SaleorWebhook:
    """Checks the signature of a Saleor webhook and saves its order or customer in NewsMAN.

    An order event (``order_created``, ``order_fully_paid``, ``order_updated``) is saved with
    ``remarketing.saveOrder``, a customer event (``customer_created``, ``customer_updated``)
    with ``subscriber.saveSubscribe``. Any other event is left alone. Register the webhooks
    with the queries of this package, so the payloads hold what the mappers read.

    ``subscriber.saveSubscribe`` subscribes again an address that had unsubscribed, so a
    customer is first looked up with ``subscriber.getByEmail``: an address NewsMAN has as
    unsubscribed, bounced, spam or inactivated is not saved (``resubscribe=True`` saves it
    anyway).

    Give one of ``saleor_url``, ``jwks`` or ``secret_key``: it says how the signature is
    checked.

    :param newsman: The blocking client of the SDK
    :param list_id: The NewsMAN list of the shop
    :param saleor_url: The address of the Saleor instance ("https://shop.example.org/graphql/").
        Its public keys are read from there at the first webhook and kept; they are read again,
        at most once a minute, when a signature names a key that is not among them.
    :param jwks: The key set of the Saleor instance, when you read and keep it yourself
    :param secret_key: The ``secretKey`` of the webhooks, when they were made with one
    :param use_sku: Send the SKU of a variant as the product id (see
        :func:`~newsman_bridge_saleor.to_order`)
    :param tz: The time zone the shop shows its times in (see
        :func:`~newsman_bridge_saleor.to_order`)
    :param ip: The IP address saved with a subscriber. Saleor does not give the one of the
        customer; "0.0.0.0" is what NewsMAN takes for "not known".
    :param resubscribe: Save every customer, which subscribes again an address that had
        unsubscribed in NewsMAN. Only for a shop where every account means the person agreed
        to receive the newsletter again. Default False.
    :raises InvalidArgumentError: When the client is not a ``Newsman``, or nothing says how the
        signature is checked
    """

    def __init__(
        self,
        newsman: Newsman,
        list_id: int | str,
        *,
        saleor_url: str | None = None,
        jwks: Mapping[str, Any] | None = None,
        secret_key: str | None = None,
        use_sku: bool = False,
        tz: datetime.tzinfo | None = None,
        ip: str = "0.0.0.0",  # noqa: S104 - a value sent to NewsMAN, nothing is bound to it.
        resubscribe: bool = False,
        _now: Callable[[], float] | None = None,
    ) -> None:
        if not isinstance(newsman, Newsman):
            raise InvalidArgumentError("SaleorWebhook takes a Newsman client (the blocking one).")
        if not saleor_url and jwks is None and not secret_key:
            raise InvalidArgumentError(
                "Give the address of Saleor (saleor_url), its key set (jwks) or the secret key "
                "of the webhooks (secret_key): the signature is checked with one of them."
            )
        self._newsman = newsman
        self._list_id = list_id
        self._saleor_url = saleor_url
        self._jwks = jwks
        self._secret_key = secret_key
        self._use_sku = use_sku
        self._tz = tz
        self._ip = ip
        self._resubscribe = resubscribe
        self._now = _now or time.monotonic
        self._lock = threading.Lock()
        self._read_at: float | None = None

    def handle(self, headers: Mapping[str, str], body: bytes) -> WebhookResult:
        """Checks one webhook request and saves its order or customer in NewsMAN.

            result = webhook.handle(request.headers, request.get_data())

        Answer Saleor with a 2xx status when this returns, whatever the result says: a payload
        that cannot be used does not get better when Saleor sends it again. Let the errors
        below become a 401 and a 5xx; after a 5xx Saleor sends the webhook again later.

        :param headers: The headers of the request (the names are read in any letter case)
        :param body: The body of the request, byte for byte as it was received
        :returns: What was saved, or why nothing was
        :raises InvalidSignatureError: When the signature is missing or wrong. Nothing is read
            from the body.
        :raises newsman.NewsmanError: When the call to NewsMAN fails
        :raises OSError: When the public keys of Saleor cannot be read
        """
        names = {str(name).lower(): value for name, value in headers.items()}
        signature = names.get("saleor-signature") or names.get("x-saleor-signature")
        if not isinstance(body, (bytes, bytearray)) or not self._is_signed(bytes(body), signature):
            raise InvalidSignatureError("The webhook is not signed by Saleor.")

        event = str(names.get("saleor-event") or names.get("x-saleor-event") or "").strip().lower()
        try:
            # Amounts stay exact: 24.99 is read as Decimal("24.99"), not as a float.
            payload = json.loads(body, parse_float=Decimal)
        except ValueError:
            payload = None
        if not isinstance(payload, Mapping):
            return WebhookResult(event, reason="The body is not a JSON object.")

        if event in ORDER_EVENTS:
            try:
                order = to_order(payload, use_sku=self._use_sku, tz=self._tz)
            except InvalidArgumentError as error:
                return WebhookResult(event, reason=error.message)
            answer: Any = OrderSync(self._newsman).save_order(self._list_id, order)

            return WebhookResult(event, "order", order, answer)

        if event in CUSTOMER_EVENTS:
            subscriber = to_subscriber(payload)
            if subscriber["email"] == "":
                return WebhookResult(event, reason="The customer has no email.")
            status = "" if self._resubscribe else self._status_in_newsman(subscriber["email"])
            if status not in ("", "subscribed"):
                return WebhookResult(
                    event,
                    reason=f"NewsMAN has the address as {status}: it is not subscribed again.",
                )
            answer = self._newsman.subscriber.save_subscribe(
                list_id=self._list_id, ip=self._ip, **subscriber
            )

            return WebhookResult(event, "subscriber", subscriber, answer)

        return WebhookResult(event, reason=f"Nothing is saved for the event {event!r}.")

    def _status_in_newsman(self, email: str) -> str:
        """The status of the address on the list ("subscribed", "unsubscribed", ...); "" when
        the address is not on it."""
        try:
            found = self._newsman.subscriber.get_by_email(list_id=self._list_id, email=email)
        except ApiError as error:
            if error.code == _NOT_ON_THE_LIST:
                return ""
            raise

        return str(found.get("status") or "") if isinstance(found, Mapping) else ""

    def _is_signed(self, body: bytes, signature: object) -> bool:
        if not isinstance(signature, str) or signature == "":
            return False
        if self._secret_key:
            return is_signature_valid(body, signature, secret_key=self._secret_key)

        jwks = self._keys(refresh=False)
        if is_signature_valid(body, signature, jwks=jwks):
            return True
        # Made with a key that is not in the set: Saleor's key may have been changed.
        key_id = signature_key_id(signature)
        keys = jwks.get("keys")
        known = [key.get("kid") for key in keys] if isinstance(keys, list) else []
        if key_id is None or key_id in known:
            return False
        fresh = self._keys(refresh=True)

        return fresh is not jwks and is_signature_valid(body, signature, jwks=fresh)

    def _keys(self, *, refresh: bool) -> Mapping[str, Any]:
        """The key set; read from Saleor at first use, and again when asked (not too often)."""
        with self._lock:
            if self._saleor_url:
                now = self._now()
                is_due = self._read_at is None or now - self._read_at >= _REFRESH_SECONDS
                if self._jwks is None or (refresh and is_due):
                    self._jwks = fetch_jwks(self._saleor_url)
                    self._read_at = now

            return self._jwks or {}
