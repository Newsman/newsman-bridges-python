"""A Saleor order and its buyer in the shapes the SDK sends to NewsMAN.

    from newsman.orders import OrderSync
    from newsman_bridge_saleor import to_order, to_subscriber

    OrderSync(newsman).save_order(list_id, to_order(payload))
    newsman.subscriber.save_subscribe(list_id=list_id, ip="0.0.0.0", **to_subscriber(payload))

``payload`` is the decoded JSON body of a webhook whose query is one of this package
(``{"order": {...}}`` or ``{"user": {...}}``), or the order or the customer itself, as any
GraphQL query with the same fields gives it. Decode the body with
``json.loads(body, parse_float=Decimal)`` to keep the amounts exact; plain floats are read
without float arithmetic too.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, TypedDict

from newsman import InvalidArgumentError
from newsman.orders import Order, create_order

__all__ = ["SubscriberRow", "to_order", "to_subscriber"]

_ZERO = Decimal(0)


class SubscriberRow(TypedDict):
    """A person as ``subscriber.save_subscribe`` and the subscriber importer take one."""

    email: str
    firstname: str
    lastname: str


def to_order(
    payload: Mapping[str, Any], *, use_sku: bool = False, tz: datetime.tzinfo | None = None
) -> Order:
    """A Saleor order as the SDK's order.

    What is read: the number, the buyer (the email of the order, which Saleor fills in for a
    guest too; the name of the customer account, or of the billing or shipping address), the
    phone of the shipping or billing address, one product per line at its unit price with tax
    and before discounts, what the discounts took off the lines (promotions, vouchers, manual
    discounts) with the voucher code, the shipping price with tax, the total with tax, the
    currency, the status (in lower case: "unfulfilled") and the date the order was placed.

    A product is sent with the id of its Saleor product (the ``id`` the GraphQL API gives) and
    the SKU of the variant bought as ``variation_code``; a variant without a SKU is named by
    its own id.

    The result is a plain dict: change it before it is sent when the shop needs something else
    (``order["status"] = "paid"``).

    :param payload: The payload of an order webhook, or the order itself
    :param use_sku: Send the SKU of the variant as the product id instead, with no variation
        code
    :param tz: The time zone the shop shows its times in, for example
        ``zoneinfo.ZoneInfo("Europe/Bucharest")``. Saleor gives the date in UTC and NewsMAN
        reads it without a zone; without ``tz`` the UTC time is sent.
    :raises InvalidArgumentError: When the payload holds no order, or the order has no email,
        total or product
    """
    order = _part(payload, "order")
    number = _text(order.get("number"))
    gross = _mapping(_mapping(order.get("total")).get("gross"))
    total = _amount(gross.get("amount"))
    if number == "" or total is None:
        raise InvalidArgumentError(
            "The payload holds no Saleor order: an order has at least its number and its total."
        )

    person = to_subscriber(order)
    shipping_address = _mapping(order.get("shippingAddress"))
    billing_address = _mapping(order.get("billingAddress"))
    fields: dict[str, Any] = {
        "order_no": number,
        "email": person["email"],
        "firstname": person["firstname"],
        "lastname": person["lastname"],
        "phone": _text(shipping_address.get("phone")) or _text(billing_address.get("phone")),
        "shipping": _gross(order.get("shippingPrice")) or _ZERO,
        "total": total,
        "currency": _text(gross.get("currency")),
        "products": [],
    }

    discount = _ZERO
    for line in _list(order.get("lines")):
        product = _line(line, use_sku)
        if product is None:
            continue
        fields["products"].append(product)
        before = _gross(line.get("undiscountedTotalPrice"))
        after = _gross(line.get("totalPrice"))
        if before is not None and after is not None:
            discount += before - after
    code = _text(order.get("voucherCode"))
    if discount > 0 or code != "":
        fields["discount"] = max(discount, _ZERO)
        fields["discount_code"] = code or None

    status = _text(order.get("status")).lower()
    if status != "":
        fields["status"] = status
    created = _date(order.get("created"), tz)
    if created is not None:
        fields["created_at"] = created

    return create_order(fields)


def to_subscriber(payload: Mapping[str, Any]) -> SubscriberRow:
    """A Saleor customer, or the buyer of an order, as a subscriber.

    For an order the email is the one the order was placed with, and a buyer without a name on
    the customer account (or without an account) gets the name of the billing address, or of
    the shipping address.

    :param payload: The payload of a customer or order webhook, or the customer or the order
        itself
    :returns: ``{"email": ..., "firstname": ..., "lastname": ...}``: what
        ``subscriber.save_subscribe`` and the subscriber importer take. The email is "" when
        the payload has none.
    """
    source = _mapping(payload)
    if isinstance(source.get("order"), Mapping):
        source = source["order"]
    is_order = "number" in source or "userEmail" in source
    if not is_order and isinstance(source.get("user"), Mapping):
        source = source["user"]

    user = _mapping(source.get("user")) if is_order else source
    email = _text(source.get("userEmail")) if is_order else ""
    if email == "":
        email = _text(user.get("email"))
    firstname = _text(user.get("firstName"))
    lastname = _text(user.get("lastName"))
    if is_order and firstname == "" and lastname == "":
        for name in ("billingAddress", "shippingAddress"):
            address = _mapping(source.get(name))
            firstname = _text(address.get("firstName"))
            lastname = _text(address.get("lastName"))
            if firstname != "" or lastname != "":
                break

    return {"email": email, "firstname": firstname, "lastname": lastname}


def _part(payload: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """The object of a webhook payload (``{"order": {...}}``), or the payload when it is one."""
    source = _mapping(payload)
    inner = source.get(name)

    return inner if isinstance(inner, Mapping) else source


def _line(line: Any, use_sku: bool) -> dict[str, Any] | None:
    line = _mapping(line)
    quantity = line.get("quantity")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
        return None
    # The price of one piece before discounts; on a line that has none, the price paid.
    price = _gross(line.get("undiscountedUnitPrice"))
    if price is None:
        price = _gross(line.get("unitPrice"))
    if price is None:
        return None

    variant = _mapping(line.get("variant"))
    variant_id = _text(line.get("productVariantId")) or _text(variant.get("id"))
    sku = _text(line.get("productSku")) or _text(variant.get("sku")) or variant_id
    if use_sku:
        id = sku
        variation = ""
    else:
        # A variant deleted after the order leaves the line without its product.
        product_id = _text(_mapping(variant.get("product")).get("id"))
        id = product_id or sku
        variation = sku if product_id else ""
    if id == "":
        return None

    return {"id": id, "quantity": quantity, "price": price, "variation_code": variation}


def _gross(taxed_money: Any) -> Decimal | None:
    """The amount with tax of a ``TaxedMoney`` (``{"gross": {"amount": ...}}``)."""
    return _amount(_mapping(_mapping(taxed_money).get("gross")).get("amount"))


def _amount(value: Any) -> Decimal | None:
    """An amount of the payload as a Decimal with the digits Saleor wrote; None for no amount."""
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        # The text of a float is its shortest exact form ("24.99"), so no float digits leak in.
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None

    return amount if amount.is_finite() else None


def _date(value: Any, tz: datetime.tzinfo | None) -> datetime.datetime | None:
    """The date of the payload ("2026-12-08T21:30:05.123456+00:00"); None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        # Python 3.10 does not read the "Z" some serializers write for UTC.
        date = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if tz is not None and date.tzinfo is not None:
        date = date.astimezone(tz)

    return date


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()
