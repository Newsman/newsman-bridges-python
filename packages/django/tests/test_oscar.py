"""The mappers read plain attributes, so plain objects stand in for the Oscar models here.

They were run on a real django-oscar project too: see the README of the package.
"""

from __future__ import annotations

import datetime
from decimal import Decimal as D
from types import SimpleNamespace as Row
from typing import Any

import pytest
from django.test import override_settings
from newsman import InvalidArgumentError
from newsman.orders import OrderSync
from newsman.testing import MockApi

from newsman_bridge_django import get_client
from newsman_bridge_django.oscar import to_order, to_subscriber


class Manager:
    """What a related manager of Django gives: ``.all()``."""

    def __init__(self, *rows: Any) -> None:
        self._rows = list(rows)

    def all(self) -> list[Any]:
        return list(self._rows)


def line(**changes: Any) -> Row:
    fields: dict[str, Any] = {
        "product_id": 23,
        "product": Row(parent_id=None),
        "partner_sku": "SKU-23",
        "upc": "5940000000231",
        "quantity": 2,
        "unit_price_incl_tax": D("24.99"),
        "line_price_before_discounts_incl_tax": D("49.98"),
        "line_price_incl_tax": D("44.98"),
    }

    return Row(**{**fields, **changes})


def order(**changes: Any) -> Row:
    fields: dict[str, Any] = {
        "number": "100042",
        "user": Row(email="john@example.org", first_name="John", last_name="Doe"),
        "guest_email": "",
        "billing_address": Row(first_name="Billing", last_name="Name"),
        "shipping_address": Row(first_name="Ship", last_name="Name", phone_number="+40712345678"),
        "currency": "RON",
        "total_incl_tax": D("59.98"),
        "shipping_incl_tax": D("15.00"),
        "surcharge_incl_tax": 0,
        "total_discount_incl_tax": D("5.00"),
        "discounts": Manager(Row(voucher_code=""), Row(voucher_code="WELCOME5")),
        "status": "Pending",
        "date_placed": datetime.datetime(2026, 12, 8, 21, 30, 5, tzinfo=datetime.timezone.utc),
        "lines": Manager(line()),
    }

    return Row(**{**fields, **changes})


def test_an_order_is_mapped_field_by_field() -> None:
    with override_settings(USE_TZ=True, TIME_ZONE="Europe/Bucharest"):
        mapped = to_order(order())

    assert mapped == {
        "order_no": "100042",
        "email": "john@example.org",
        "firstname": "John",
        "lastname": "Doe",
        "phone": "+40712345678",
        "status": "Pending",
        "created_at": "2026-12-08 23:30:05",
        "discount": "5.00",
        "discount_code": "WELCOME5",
        "shipping": "15.00",
        "fees": 0,
        "total": "59.98",
        "currency": "RON",
        "products": [{"id": 23, "quantity": 2, "price": "24.99", "variation_code": ""}],
    }


def test_a_date_without_a_zone_is_written_as_it_is() -> None:
    mapped = to_order(order(date_placed=datetime.datetime(2026, 12, 8, 21, 30, 5)))

    assert mapped["created_at"] == "2026-12-08 21:30:05"


def test_a_guest_order_takes_the_guest_email_and_the_name_of_the_billing_address() -> None:
    mapped = to_order(order(user=None, guest_email="guest@example.org"))

    assert (mapped["email"], mapped["firstname"], mapped["lastname"]) == (
        "guest@example.org",
        "Billing",
        "Name",
    )


def test_a_guest_order_without_a_billing_address_takes_the_shipping_name() -> None:
    mapped = to_order(order(user=None, guest_email="guest@example.org", billing_address=None))

    assert (mapped["firstname"], mapped["lastname"]) == ("Ship", "Name")


def test_a_user_without_a_name_gets_the_name_of_the_address() -> None:
    user = Row(email="john@example.org", first_name="", last_name="")

    assert to_subscriber(order(user=user)) == {
        "email": "john@example.org",
        "firstname": "Billing",
        "lastname": "Name",
    }


def test_an_order_without_discount_sends_none() -> None:
    mapped = to_order(order(total_discount_incl_tax=D("0.00"), discounts=Manager()))

    assert "discount" not in mapped
    assert "discount_code" not in mapped


def test_a_discount_from_an_offer_has_no_code() -> None:
    mapped = to_order(order(discounts=Manager(Row(voucher_code=""))))

    assert mapped["discount"] == "5.00"
    assert mapped["discount_code"] is None


def test_free_shipping_keeps_the_decimals_of_the_shop() -> None:
    assert to_order(order(shipping_incl_tax=D("0.00")))["shipping"] == "0.00"
    assert to_order(order(shipping_incl_tax=None))["shipping"] == 0


def test_surcharges_are_sent_as_fees_and_an_order_without_phone_sends_it_empty() -> None:
    mapped = to_order(order(surcharge_incl_tax=D("3.50"), shipping_address=None))

    assert mapped["fees"] == "3.50"
    assert mapped["phone"] == ""


def test_a_child_product_is_sent_with_the_id_of_its_parent_and_its_own_code() -> None:
    child = line(product_id=31, product=Row(parent_id=30), upc="UPC-RED-M")
    no_upc = line(product_id=32, product=Row(parent_id=30), upc=None, partner_sku="SKU-BLUE-M")

    products = to_order(order(lines=Manager(child, no_upc)))["products"]

    assert products == [
        {"id": 30, "quantity": 2, "price": "24.99", "variation_code": "UPC-RED-M"},
        {"id": 30, "quantity": 2, "price": "24.99", "variation_code": "SKU-BLUE-M"},
    ]


def test_use_sku_sends_the_partner_sku_as_the_id() -> None:
    child = line(product_id=31, product=Row(parent_id=30))

    products = to_order(order(lines=Manager(line(), child)), use_sku=True)["products"]

    assert [product["id"] for product in products] == ["SKU-23", "SKU-23"]
    assert [product["variation_code"] for product in products] == ["", ""]


def test_a_deleted_product_is_sent_with_its_upc_or_sku() -> None:
    gone = line(product_id=None, product=None)
    nothing = line(product_id=None, product=None, upc="", partner_sku="")

    products = to_order(order(lines=Manager(gone, nothing, line())))["products"]

    assert [product["id"] for product in products] == ["5940000000231", 23]


def test_a_line_without_a_unit_price_takes_the_line_price_over_the_quantity() -> None:
    odd = line(quantity=3, unit_price_incl_tax=None, line_price_before_discounts_incl_tax=D("10"))

    products = to_order(order(lines=Manager(odd)))["products"]

    assert products[0]["price"] == "3.33"


def test_a_line_with_no_quantity_is_left_out() -> None:
    products = to_order(order(lines=Manager(line(quantity=0), line())))["products"]

    assert len(products) == 1


def test_the_lines_can_be_a_plain_list() -> None:
    assert len(to_order(order(lines=[line(), line(product_id=24)]))["products"]) == 2


@pytest.mark.parametrize("wrong", [object(), Row(number="", total_incl_tax=D("1")), Row(number=7)])
def test_what_is_not_an_order_is_refused(wrong: object) -> None:
    with pytest.raises(InvalidArgumentError, match="not a django-oscar order"):
        to_order(wrong)


def test_an_order_without_products_or_email_is_refused_by_the_sdk() -> None:
    with pytest.raises(InvalidArgumentError, match="at least one product"):
        to_order(order(lines=Manager()))
    with pytest.raises(InvalidArgumentError, match="email"):
        to_order(order(user=None, guest_email=""))


def test_a_user_is_mapped_as_a_subscriber() -> None:
    user = Row(email=" ana@example.org ", first_name="Ana", last_name=None)

    assert to_subscriber(user) == {"email": "ana@example.org", "firstname": "Ana", "lastname": ""}


def test_the_mapped_order_is_what_order_sync_sends(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})

    OrderSync(get_client()).save_orders(1000, [to_order(order())])

    request = api.last_request
    assert request is not None
    assert request.operation == "remarketing.saveOrders"
    assert request.params["orders"][0]["order_no"] == "100042"
    assert request.params["orders"][0]["products"][0]["price"] == "24.99"
