"""The mappers, on the payloads a real Saleor 3.23 sent (see ``helpers``) and on changed copies."""

from __future__ import annotations

import copy
import datetime
import json
from decimal import Decimal as D
from typing import Any

import pytest
from newsman import InvalidArgumentError

from newsman_bridge_saleor import to_order, to_subscriber

from .helpers import fixture, payload


def order(name: str = "order_created_guest", **changes: Any) -> dict[str, Any]:
    """The order of a kept webhook, with some of its fields changed."""
    kept: dict[str, Any] = copy.deepcopy(payload(name)["order"])
    kept.update(changes)

    return kept


def line(**changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "quantity": 2,
        "productSku": "TEE-S",
        "productVariantId": "UHJvZHVjdFZhcmlhbnQ6MzQ4",
        "undiscountedUnitPrice": {"gross": {"amount": 24.99}},
        "undiscountedTotalPrice": {"gross": {"amount": 49.98}},
        "totalPrice": {"gross": {"amount": 49.98}},
        "variant": {"product": {"id": "UHJvZHVjdDoxMzQ="}},
    }

    return {**fields, **changes}


def test_the_order_of_a_guest_is_mapped_field_by_field() -> None:
    mapped = to_order(payload("order_created_guest"))

    assert mapped == {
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
        "products": [
            {
                "id": "UHJvZHVjdDoxMzQ=",
                "quantity": 2,
                "price": "20.0",
                "variation_code": "328223580",
            },
            # A variant without a SKU is named by its own id.
            {
                "id": "UHJvZHVjdDoxNTI=",
                "quantity": 3,
                "price": "1.99",
                "variation_code": "UHJvZHVjdFZhcmlhbnQ6Mzg0",
            },
        ],
    }


def test_the_order_of_a_customer_with_a_free_shipping_voucher_is_mapped() -> None:
    mapped = to_order(payload("order_created_customer"))

    assert mapped["order_no"] == "22"
    assert mapped["email"] == "sdk-saleor-3@newsman.dev"
    # The account has no name: the one of the billing address is used.
    assert (mapped["firstname"], mapped["lastname"]) == ("Ana", "Trial")
    # The voucher made the shipping free; what is left is the promotion on one product.
    assert mapped["shipping"] == "0"
    assert mapped["discount"] == "0.60"
    assert mapped["discount_code"] == "FREESHIPPING"
    assert mapped["total"] == "45.37"


@pytest.mark.parametrize("name", ["order_created_guest", "order_created_customer"])
def test_products_minus_discount_plus_shipping_is_the_total(name: str) -> None:
    mapped = to_order(payload(name))

    products = D(0)
    for product in mapped["products"]:
        products += D(str(product["price"])) * D(product["quantity"])

    assert products - D(str(mapped["discount"])) + D(str(mapped["shipping"])) == D(
        str(mapped["total"])
    )


def test_a_body_decoded_with_decimals_gives_the_same_order() -> None:
    body = fixture("order_created_guest")[1]

    assert to_order(json.loads(body, parse_float=D)) == to_order(json.loads(body))


def test_amounts_are_added_without_float_arithmetic() -> None:
    lines = [
        line(
            undiscountedTotalPrice={"gross": {"amount": 0.3}}, totalPrice={"gross": {"amount": 0.1}}
        ),
        line(
            undiscountedTotalPrice={"gross": {"amount": 0.7}}, totalPrice={"gross": {"amount": 0.6}}
        ),
    ]

    # As floats: (0.3 - 0.1) + (0.7 - 0.6) = 0.29999999999999993
    assert to_order(order(lines=lines))["discount"] == "0.3"


def test_the_order_itself_can_be_given_in_place_of_the_payload() -> None:
    assert to_order(order()) == to_order(payload("order_created_guest"))


def test_the_sku_can_be_sent_as_the_product_id() -> None:
    mapped = to_order(payload("order_created_guest"), use_sku=True)

    assert mapped["products"] == [
        {"id": "328223580", "quantity": 2, "price": "20.0", "variation_code": ""},
        {"id": "UHJvZHVjdFZhcmlhbnQ6Mzg0", "quantity": 3, "price": "1.99", "variation_code": ""},
    ]


def test_a_line_whose_variant_was_deleted_is_sent_with_its_sku() -> None:
    mapped = to_order(order(lines=[line(variant=None)]))

    assert mapped["products"] == [
        {"id": "TEE-S", "quantity": 2, "price": "24.99", "variation_code": ""}
    ]


def test_a_line_without_a_quantity_a_price_or_an_id_is_left_out() -> None:
    lines = [
        line(quantity=0),
        line(quantity=None),
        line(undiscountedUnitPrice=None),
        line(productSku=None, productVariantId=None, variant=None),
        "not a line",
        line(),
    ]

    assert len(to_order(order(lines=lines))["products"]) == 1


def test_the_price_paid_is_used_when_the_price_before_discounts_is_missing() -> None:
    lines = [line(undiscountedUnitPrice=None, unitPrice={"gross": {"amount": 19.5}})]

    assert to_order(order(lines=lines))["products"][0]["price"] == "19.5"


def test_an_order_without_discount_or_voucher_has_no_discount_fields() -> None:
    mapped = to_order(order(voucherCode=None, lines=[line()]))

    assert "discount" not in mapped
    assert "discount_code" not in mapped


def test_a_discount_without_a_voucher_is_sent_with_no_code() -> None:
    lines = [line(totalPrice={"gross": {"amount": 44.98}})]
    mapped = to_order(order(voucherCode=None, lines=lines))

    assert mapped["discount"] == "5.00"
    assert mapped["discount_code"] is None


def test_an_order_with_nothing_but_the_required_parts_is_mapped() -> None:
    bare = {
        "number": "7",
        "userEmail": "ana@newsman.dev",
        "user": None,
        "billingAddress": None,
        "shippingAddress": None,
        "total": {"gross": {"amount": 49.98, "currency": "EUR"}},
        "shippingPrice": None,
        "voucherCode": None,
        "lines": [line()],
    }

    assert to_order({"order": bare}) == {
        "order_no": "7",
        "email": "ana@newsman.dev",
        "firstname": "",
        "lastname": "",
        "phone": "",
        "shipping": "0",
        "fees": 0,
        "total": "49.98",
        "currency": "EUR",
        "products": [
            {
                "id": "UHJvZHVjdDoxMzQ=",
                "quantity": 2,
                "price": "24.99",
                "variation_code": "TEE-S",
            }
        ],
    }


def test_the_phone_of_the_billing_address_is_used_when_shipping_has_none() -> None:
    mapped = to_order(
        order(
            shippingAddress={"firstName": "Ana", "lastName": "Trial", "phone": ""},
            billingAddress={"firstName": "Ana", "lastName": "Trial", "phone": "+40799999999"},
        )
    )

    assert mapped["phone"] == "+40799999999"


def test_the_date_is_sent_in_utc_unless_a_time_zone_is_given() -> None:
    winter = order(created="2026-12-08T23:05:29.891084+00:00")
    bucharest = datetime.timezone(datetime.timedelta(hours=2))

    assert to_order(winter)["created_at"] == "2026-12-08 23:05:29"
    assert to_order(winter, tz=bucharest)["created_at"] == "2026-12-09 01:05:29"
    assert to_order(order(created="2026-12-08T23:05:29Z"))["created_at"] == "2026-12-08 23:05:29"


def test_a_date_that_cannot_be_read_is_left_out() -> None:
    assert "created_at" not in to_order(order(created="yesterday"))
    assert "created_at" not in to_order(order(created=None))


def test_a_payload_without_an_order_is_refused() -> None:
    wrongs: list[Any] = [{}, {"user": {"email": "ana@newsman.dev"}}, {"order": None}, []]
    for wrong in wrongs:
        with pytest.raises(InvalidArgumentError, match="holds no Saleor order"):
            to_order(wrong)


def test_an_order_without_an_email_or_a_product_is_refused() -> None:
    with pytest.raises(InvalidArgumentError, match="email"):
        to_order(order(userEmail=None))
    with pytest.raises(InvalidArgumentError, match="at least one product"):
        to_order(order(lines=[]))
    with pytest.raises(InvalidArgumentError, match="at least one product"):
        to_order(order(lines=None))


def test_the_email_of_the_account_is_used_when_the_order_has_none() -> None:
    account = {"email": "account@newsman.dev", "firstName": "Maria", "lastName": "Pop"}
    mapped = to_order(order(userEmail="", user=account))

    assert mapped["email"] == "account@newsman.dev"
    # The name of the account comes before the one of an address.
    assert (mapped["firstname"], mapped["lastname"]) == ("Maria", "Pop")


def test_a_customer_becomes_a_subscriber() -> None:
    assert to_subscriber(payload("customer_updated")) == {
        "email": "sdk-saleor-2@newsman.dev",
        "firstname": "Ioana",
        "lastname": "Trial",
    }
    # A customer made without a name.
    assert to_subscriber(payload("customer_created")) == {
        "email": "sdk-saleor-3@newsman.dev",
        "firstname": "",
        "lastname": "",
    }


def test_the_customer_itself_can_be_given_in_place_of_the_payload() -> None:
    customer = {"email": " ana@newsman.dev ", "firstName": "Ana", "lastName": None}

    assert to_subscriber(customer) == {
        "email": "ana@newsman.dev",
        "firstname": "Ana",
        "lastname": "",
    }


def test_the_buyer_of_an_order_becomes_a_subscriber() -> None:
    expected = {"email": "sdk-saleor-1@newsman.dev", "firstname": "Ana", "lastname": "Trial"}

    assert to_subscriber(payload("order_created_guest")) == expected
    assert to_subscriber(order()) == expected


def test_the_shipping_name_is_used_when_the_billing_address_has_none() -> None:
    guest = order(
        billingAddress=None,
        shippingAddress={"firstName": "Ship", "lastName": "Name", "phone": ""},
    )

    assert to_subscriber(guest)["firstname"] == "Ship"


def test_a_payload_without_a_person_gives_an_empty_subscriber() -> None:
    empty = {"email": "", "firstname": "", "lastname": ""}

    assert to_subscriber({}) == empty
    assert to_subscriber({"user": None}) == empty
    assert to_subscriber("nothing") == empty  # type: ignore[arg-type]
