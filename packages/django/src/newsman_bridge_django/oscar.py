"""django-oscar: an order and its buyer in the shapes the SDK sends to NewsMAN.

    from newsman.orders import OrderSync
    from newsman_bridge_django import get_client
    from newsman_bridge_django.oscar import to_order, to_subscriber

    OrderSync(get_client()).save_order(list_id, to_order(order))
    get_client().subscriber.save_subscribe(list_id=list_id, ip="0.0.0.0", **to_subscriber(order))

The functions only read the objects they are given; the package does not require django-oscar.
Load what they read in one go::

    Order.objects.select_related("user", "billing_address", "shipping_address").prefetch_related(
        "lines__product", "discounts", "surcharges"
    )
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any

from django.utils import timezone
from newsman import InvalidArgumentError
from newsman.orders import Order, create_order

__all__ = ["to_order", "to_subscriber"]

_CENT = Decimal("0.01")


def to_order(order: Any, *, use_sku: bool = False) -> Order:
    """An Oscar order (``oscar.apps.order.models.Order``) as the SDK's order.

    What is read: the number, the buyer (the user of the order, or the guest email with the
    name of the billing or shipping address), the phone of the shipping address, one product
    per line at its unit price with tax and before discounts, the discount of the lines with
    the voucher code, the shipping charge with tax, the surcharges as fees, the total with tax,
    the currency, the status and the date the order was placed (in the time zone of the
    project).

    A product is sent with its Oscar product id. For a child product (a variant) the id is the
    parent's and the variant's UPC, or its partner SKU, goes in ``variation_code``.

    The result is a plain dict: change it before it is sent when the shop needs something else
    (``order["status"] = "paid"``).

    :param order: The Oscar order
    :param use_sku: Send the partner SKU of a line (or its UPC) as the product id instead
    :raises InvalidArgumentError: When the object is not an Oscar order, or the order has no
        email, total or product
    """
    number = _text(getattr(order, "number", None))
    total = getattr(order, "total_incl_tax", None)
    if number == "" or total is None:
        raise InvalidArgumentError(
            "The object is not a django-oscar order: pass an oscar.apps.order.models.Order."
        )

    person = to_subscriber(order)
    fields: dict[str, Any] = {
        "order_no": number,
        "email": person["email"],
        "firstname": person["firstname"],
        "lastname": person["lastname"],
        "phone": _text(getattr(getattr(order, "shipping_address", None), "phone_number", None)),
        "shipping": _amount(getattr(order, "shipping_incl_tax", None)),
        "fees": _amount(getattr(order, "surcharge_incl_tax", None)),
        "total": total,
        "currency": _text(getattr(order, "currency", None)),
        "products": [],
    }

    discount = getattr(order, "total_discount_incl_tax", None) or 0
    code = ""
    for entry in _all(getattr(order, "discounts", None)):
        code = _text(getattr(entry, "voucher_code", None))
        if code != "":
            break
    if discount > 0 or code != "":
        fields["discount"] = discount
        fields["discount_code"] = code or None

    status = _text(getattr(order, "status", None))
    if status != "":
        fields["status"] = status
    placed = getattr(order, "date_placed", None)
    if isinstance(placed, datetime.datetime):
        # The time the shop shows: NewsMAN reads the text without a zone.
        fields["created_at"] = timezone.localtime(placed) if timezone.is_aware(placed) else placed

    for line in _all(getattr(order, "lines", None)):
        product = _line(line, use_sku)
        if product is not None:
            fields["products"].append(product)

    return create_order(fields)


def to_subscriber(source: Any) -> dict[str, str]:
    """The buyer of an Oscar order, or a user of the project, as a subscriber.

    For an order of a guest the name is the one of the billing address, or of the shipping
    address.

    :param source: An Oscar order, or a user (``email``, ``first_name``, ``last_name``)
    :returns: ``{"email": ..., "firstname": ..., "lastname": ...}``: what
        ``subscriber.save_subscribe`` and the subscriber importer take
    """
    is_order = hasattr(source, "number") and hasattr(source, "guest_email")
    user = getattr(source, "user", None) if is_order else source
    email = _text(getattr(user, "email", None))
    if email == "" and is_order:
        email = _text(getattr(source, "guest_email", None))
    firstname = _text(getattr(user, "first_name", None))
    lastname = _text(getattr(user, "last_name", None))
    if is_order and firstname == "" and lastname == "":
        for name in ("billing_address", "shipping_address"):
            address = getattr(source, name, None)
            firstname = _text(getattr(address, "first_name", None))
            lastname = _text(getattr(address, "last_name", None))
            if firstname != "" or lastname != "":
                break

    return {"email": email, "firstname": firstname, "lastname": lastname}


def _line(line: Any, use_sku: bool) -> dict[str, Any] | None:
    quantity = getattr(line, "quantity", None) or 0
    if quantity <= 0:
        return None
    # The site price of one piece; on a line that has none, the line price over the quantity.
    price = getattr(line, "unit_price_incl_tax", None)
    if price is None:
        before = getattr(line, "line_price_before_discounts_incl_tax", None)
        if before is None:
            before = getattr(line, "line_price_incl_tax", None) or 0
        price = (Decimal(before) / quantity).quantize(_CENT)

    sku = _text(getattr(line, "partner_sku", None))
    upc = _text(getattr(line, "upc", None))
    product_id = getattr(line, "product_id", None)
    if use_sku:
        id: Any = sku or upc or product_id
        variation = ""
    else:
        # A child product is a variant of its parent.
        parent_id = getattr(getattr(line, "product", None), "parent_id", None)
        id = parent_id or product_id or upc or sku
        variation = (upc or sku) if parent_id else ""
    if id is None or id == "":
        return None

    return {"id": id, "quantity": quantity, "price": price, "variation_code": variation}


def _amount(value: Any) -> Any:
    return 0 if value is None else value


def _all(related: Any) -> list[Any]:
    """The rows of a related manager, or of a plain list."""
    if related is None:
        return []
    every = getattr(related, "all", None)

    return list(every() if callable(every) else related)


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()
