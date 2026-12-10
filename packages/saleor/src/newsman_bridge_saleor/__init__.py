"""NewsMAN for Saleor: the orders and the customers of a Saleor shop, saved in NewsMAN.

Saleor tells an app what happens in the shop through webhooks. This package gives the app
what it needs to pass that on to NewsMAN:

- the subscription queries to register the webhooks with (``ORDER_CREATED_QUERY``, ...);
- ``is_signature_valid`` and ``fetch_jwks``, to check that a webhook comes from Saleor;
- ``to_order`` and ``to_subscriber``, which turn a payload into what the SDK sends;
- ``SaleorWebhook``, which does the three steps for one request.

    from newsman import Newsman
    from newsman_bridge_saleor import InvalidSignatureError, SaleorWebhook

    webhook = SaleorWebhook(
        Newsman(token), list_id, saleor_url="https://shop.example.org/graphql/"
    )
    result = webhook.handle(headers, body)      # raises InvalidSignatureError

Saleor itself is not needed to install or to import the package.
"""

from __future__ import annotations

from ._version import __version__
from .mappers import SubscriberRow, to_order, to_subscriber
from .queries import (
    CUSTOMER_CREATED_QUERY,
    CUSTOMER_EVENTS,
    CUSTOMER_FRAGMENT,
    CUSTOMER_UPDATED_QUERY,
    ORDER_CREATED_QUERY,
    ORDER_EVENTS,
    ORDER_FRAGMENT,
    ORDER_FULLY_PAID_QUERY,
    ORDER_UPDATED_QUERY,
    subscription_query,
)
from .signature import JWKS_PATH, fetch_jwks, is_signature_valid, signature_key_id
from .webhook import InvalidSignatureError, SaleorWebhook, WebhookResult

__all__ = [
    "CUSTOMER_CREATED_QUERY",
    "CUSTOMER_EVENTS",
    "CUSTOMER_FRAGMENT",
    "CUSTOMER_UPDATED_QUERY",
    "JWKS_PATH",
    "ORDER_CREATED_QUERY",
    "ORDER_EVENTS",
    "ORDER_FRAGMENT",
    "ORDER_FULLY_PAID_QUERY",
    "ORDER_UPDATED_QUERY",
    "InvalidSignatureError",
    "SaleorWebhook",
    "SubscriberRow",
    "WebhookResult",
    "__version__",
    "fetch_jwks",
    "is_signature_valid",
    "signature_key_id",
    "subscription_query",
    "to_order",
    "to_subscriber",
]
