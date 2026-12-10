from __future__ import annotations

import re

import pytest
from newsman import InvalidArgumentError

from newsman_bridge_saleor import (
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

from .helpers import payload


def top_fields(fragment: str) -> set[str]:
    """The fields a fragment asks for at its first level."""
    return set(re.findall(r"^  (\w+)", fragment, flags=re.MULTILINE))


@pytest.mark.parametrize(
    ("query", "type_name"),
    [
        (ORDER_CREATED_QUERY, "OrderCreated"),
        (ORDER_FULLY_PAID_QUERY, "OrderFullyPaid"),
        (ORDER_UPDATED_QUERY, "OrderUpdated"),
    ],
)
def test_an_order_query_subscribes_to_its_event_and_asks_for_the_order(
    query: str, type_name: str
) -> None:
    assert query.startswith("subscription {\n  event {\n")
    assert f"... on {type_name} {{\n      order {{\n        ...NewsmanOrder\n" in query
    assert query.endswith(ORDER_FRAGMENT)
    assert query.count("... on ") == 1


@pytest.mark.parametrize(
    ("query", "type_name"),
    [(CUSTOMER_CREATED_QUERY, "CustomerCreated"), (CUSTOMER_UPDATED_QUERY, "CustomerUpdated")],
)
def test_a_customer_query_subscribes_to_its_event_and_asks_for_the_user(
    query: str, type_name: str
) -> None:
    assert f"... on {type_name} {{\n      user {{\n        ...NewsmanCustomer\n" in query
    assert query.endswith(CUSTOMER_FRAGMENT)


def test_one_query_can_cover_several_events_with_each_fragment_written_once() -> None:
    query = subscription_query(
        "order_created", "order_fully_paid", "customer_created", "order_created"
    )

    assert query.count("... on ") == 3
    assert query.count("fragment NewsmanOrder on Order {") == 1
    assert query.count("fragment NewsmanCustomer on User {") == 1
    assert query.index("OrderCreated") < query.index("OrderFullyPaid")
    assert query.index("OrderFullyPaid") < query.index("CustomerCreated")


def test_braces_are_balanced_in_every_query() -> None:
    for event in sorted(ORDER_EVENTS | CUSTOMER_EVENTS):
        query = subscription_query(event)

        assert query.count("{") == query.count("}")


def test_the_events_are_named_as_the_saleor_event_header_names_them() -> None:
    assert {"order_created", "order_fully_paid", "order_updated"} == ORDER_EVENTS
    assert {"customer_created", "customer_updated"} == CUSTOMER_EVENTS


def test_an_event_without_a_query_is_refused() -> None:
    with pytest.raises(InvalidArgumentError, match="No query for the event 'order_cancelled'"):
        subscription_query("order_created", "order_cancelled")


def test_no_event_is_refused() -> None:
    with pytest.raises(InvalidArgumentError, match="at least one event"):
        subscription_query()


def test_a_real_order_payload_holds_exactly_the_fields_the_fragment_asks_for() -> None:
    order = payload("order_created_customer")["order"]

    assert set(order) == top_fields(ORDER_FRAGMENT)
    assert set(order["lines"][0]) == {
        "quantity",
        "productSku",
        "productVariantId",
        "undiscountedUnitPrice",
        "undiscountedTotalPrice",
        "totalPrice",
        "variant",
    }


def test_a_real_customer_payload_holds_exactly_the_fields_the_fragment_asks_for() -> None:
    assert set(payload("customer_created")["user"]) == top_fields(CUSTOMER_FRAGMENT)
