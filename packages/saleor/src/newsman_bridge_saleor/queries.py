"""The subscription queries of the webhooks an app registers in Saleor.

A webhook of Saleor carries a GraphQL subscription query: it says what the webhook is sent
for and which fields the payload holds. The queries here ask for exactly the fields the
mappers of this package read.

    from newsman_bridge_saleor import ORDER_CREATED_QUERY, subscription_query

    # One webhook per event ...
    {"name": "NewsMAN orders", "targetUrl": url, "query": ORDER_CREATED_QUERY}
    # ... or one webhook for several events.
    {"name": "NewsMAN", "targetUrl": url, "query": subscription_query("order_created",
                                                                      "customer_created")}

Saleor reads the events of a webhook from its query, so ``asyncEvents`` can be left out.
The app needs the permission ``MANAGE_ORDERS`` for the order events and ``MANAGE_USERS`` for
the customer events.
"""

from __future__ import annotations

from typing import Final

from newsman import InvalidArgumentError

__all__ = [
    "CUSTOMER_CREATED_QUERY",
    "CUSTOMER_EVENTS",
    "CUSTOMER_FRAGMENT",
    "CUSTOMER_UPDATED_QUERY",
    "ORDER_CREATED_QUERY",
    "ORDER_EVENTS",
    "ORDER_FRAGMENT",
    "ORDER_FULLY_PAID_QUERY",
    "ORDER_UPDATED_QUERY",
    "subscription_query",
]

#: The fields of an order that :func:`~newsman_bridge_saleor.to_order` reads.
ORDER_FRAGMENT: Final = """\
fragment NewsmanOrder on Order {
  number
  status
  created
  userEmail
  user {
    email
    firstName
    lastName
  }
  billingAddress {
    firstName
    lastName
    phone
  }
  shippingAddress {
    firstName
    lastName
    phone
  }
  total {
    gross {
      amount
      currency
    }
  }
  shippingPrice {
    gross {
      amount
    }
  }
  voucherCode
  lines {
    quantity
    productSku
    productVariantId
    undiscountedUnitPrice {
      gross {
        amount
      }
    }
    undiscountedTotalPrice {
      gross {
        amount
      }
    }
    totalPrice {
      gross {
        amount
      }
    }
    variant {
      product {
        id
      }
    }
  }
}
"""

#: The fields of a customer that :func:`~newsman_bridge_saleor.to_subscriber` reads.
CUSTOMER_FRAGMENT: Final = """\
fragment NewsmanCustomer on User {
  email
  firstName
  lastName
}
"""

#: Event (the value of the ``Saleor-Event`` header) => the name of its type in the schema.
_ORDER_TYPES: Final = {
    "order_created": "OrderCreated",
    "order_fully_paid": "OrderFullyPaid",
    "order_updated": "OrderUpdated",
}
_CUSTOMER_TYPES: Final = {
    "customer_created": "CustomerCreated",
    "customer_updated": "CustomerUpdated",
}

#: The order events this package has a query for, as the ``Saleor-Event`` header names them.
ORDER_EVENTS: Final = frozenset(_ORDER_TYPES)
#: The customer events this package has a query for.
CUSTOMER_EVENTS: Final = frozenset(_CUSTOMER_TYPES)


def subscription_query(*events: str) -> str:
    """The subscription query of one webhook that is sent for the events given.

        query = subscription_query("order_created", "order_fully_paid", "customer_created")

    :param events: Names from :data:`ORDER_EVENTS` and :data:`CUSTOMER_EVENTS`
    :raises InvalidArgumentError: When no event is given, or a name is not one of them
    """
    if not events:
        raise InvalidArgumentError("Give at least one event, for example 'order_created'.")

    selections: list[str] = []
    fragments: list[str] = []
    for event in dict.fromkeys(events):
        if event in _ORDER_TYPES:
            type_name, field, spread, fragment = (
                _ORDER_TYPES[event],
                "order",
                "NewsmanOrder",
                ORDER_FRAGMENT,
            )
        elif event in _CUSTOMER_TYPES:
            type_name, field, spread, fragment = (
                _CUSTOMER_TYPES[event],
                "user",
                "NewsmanCustomer",
                CUSTOMER_FRAGMENT,
            )
        else:
            known = ", ".join(sorted(ORDER_EVENTS | CUSTOMER_EVENTS))
            raise InvalidArgumentError(f"No query for the event {event!r}. Known events: {known}.")
        selections.append(
            f"    ... on {type_name} {{\n      {field} {{\n        ...{spread}\n      }}\n    }}\n"
        )
        if fragment not in fragments:
            fragments.append(fragment)

    return "subscription {\n  event {\n" + "".join(selections) + "  }\n}\n" + "".join(fragments)


#: An order was placed.
ORDER_CREATED_QUERY: Final = subscription_query("order_created")
#: An order was paid in full.
ORDER_FULLY_PAID_QUERY: Final = subscription_query("order_fully_paid")
#: An order changed (its status, its lines, its addresses).
ORDER_UPDATED_QUERY: Final = subscription_query("order_updated")
#: A customer account was made.
CUSTOMER_CREATED_QUERY: Final = subscription_query("customer_created")
#: A customer account changed.
CUSTOMER_UPDATED_QUERY: Final = subscription_query("customer_updated")
