# NewsMAN for Saleor

Send the orders and the customers of a [Saleor](https://saleor.io) shop to
[NewsMAN](https://www.newsman.com). Saleor tells an app what happens in the shop through
webhooks; this package gives the app the four pieces it needs to pass that on:

- the **subscription queries** to register the webhooks with;
- a **signature check**, so the app knows a webhook really comes from its Saleor;
- **mappers** that turn a webhook payload into the order and the subscriber NewsMAN takes;
- **`SaleorWebhook`**, a small object that does the three steps for one request.

Built on the NewsMAN Python SDK (`newsman-sdk`). Saleor itself is not installed with it, and
no web framework is: the package works in any Python service that can receive a POST.

- Python 3.10 or newer
- Saleor 3.23 (webhooks with subscription queries, signed with the key of the instance)

## Install

```bash
pip install newsman-bridge-saleor
```

## 1. Register the webhooks

A webhook of Saleor carries a GraphQL subscription query that says which events it is sent
for and what the payload holds. Use the queries of this package: they ask for exactly the
fields the mappers read.

| Query | Sent when | Saved in NewsMAN as |
| --- | --- | --- |
| `ORDER_CREATED_QUERY` | an order is placed | an order |
| `ORDER_FULLY_PAID_QUERY` | an order is paid in full | an order |
| `ORDER_UPDATED_QUERY` | an order changes | an order |
| `CUSTOMER_CREATED_QUERY` | a customer account is made | a subscriber |
| `CUSTOMER_UPDATED_QUERY` | a customer account changes | a subscriber |

`subscription_query("order_created", "customer_created", ...)` gives one query for several
events, for an app that wants a single webhook.

Register a webhook with the `webhookCreate` mutation, called with the token of your app. The
events are read from the query, so `asyncEvents` can be left out:

```python
from newsman_bridge_saleor import subscription_query

mutation = """
mutation ($input: WebhookCreateInput!) {
  webhookCreate(input: $input) {
    webhook { id asyncEvents { eventType } }
    errors { field message }
  }
}
"""
variables = {
    "input": {
        "name": "NewsMAN",
        "targetUrl": "https://app.example.org/saleor/webhook",
        "query": subscription_query("order_created", "order_fully_paid", "customer_created"),
    }
}
# POST {"query": mutation, "variables": variables} to https://shop.example.org/graphql/
# with the header "Authorization: Bearer <app token>".
```

The app needs the permission `MANAGE_ORDERS` for the order events and `MANAGE_USERS` for the
customer events. Do not give the webhook a `secretKey`: without one Saleor signs with its own
key, which is what the examples below check.

Which events to pick:

- `order_created` alone is enough to have every order in NewsMAN, with the status it had
  when it was placed. Add `order_fully_paid` or `order_updated` to send the order again when
  it changes; an order NewsMAN received a moment ago is not saved a second time.
- The customer events save the customer as a **subscriber of the list**, so register them
  only when an account in your shop means the person agreed to receive the newsletter.
  Otherwise leave them out and call `to_subscriber` yourself where the person gives their
  consent. An address NewsMAN has as unsubscribed, bounced, spam or inactivated is not
  subscribed again: the receiver looks it up first (`subscriber.getByEmail`) and leaves it
  alone (`resubscribe=True` saves every customer, which subscribes those again).

## 2. Receive them

`SaleorWebhook.handle(headers, body)` checks the signature, picks the mapper by the
`Saleor-Event` header and saves the result in NewsMAN.

Plain Python, with the standard library only:

```python
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

from newsman import Newsman, NewsmanError
from newsman_bridge_saleor import InvalidSignatureError, SaleorWebhook

webhook = SaleorWebhook(
    Newsman(os.environ["NEWSMAN_API_TOKEN"], timeout=10),
    os.environ["NEWSMAN_LIST_ID"],
    saleor_url="https://shop.example.org/graphql/",
)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            result = webhook.handle(self.headers, body)
        except InvalidSignatureError:
            status = 401
        except (NewsmanError, OSError):
            status = 503  # Saleor sends the webhook again later
        else:
            status = 200
            print(result.event, result.saved or result.reason)
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


HTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
```

Flask:

```python
import os

from flask import Flask, request
from newsman import Newsman, NewsmanError
from newsman_bridge_saleor import InvalidSignatureError, SaleorWebhook

app = Flask(__name__)
webhook = SaleorWebhook(
    Newsman(os.environ["NEWSMAN_API_TOKEN"], timeout=10),
    os.environ["NEWSMAN_LIST_ID"],
    saleor_url="https://shop.example.org/graphql/",
)


@app.post("/saleor/webhook")
def saleor_webhook():
    try:
        result = webhook.handle(request.headers, request.get_data())
    except InvalidSignatureError:
        return "", 401
    except (NewsmanError, OSError):
        return "", 503  # Saleor sends the webhook again later

    return {"event": result.event, "saved": result.saved, "reason": result.reason}
```

What `handle` gives back is a `WebhookResult`:

| Field | Holds |
| --- | --- |
| `event` | the event, as the `Saleor-Event` header names it: `"order_created"` |
| `saved` | `"order"`, `"subscriber"`, or `""` when nothing was saved |
| `data` | what was sent to NewsMAN (the order or the subscriber) |
| `answer` | what NewsMAN answered: the id of the purchase, or of the subscriber |
| `reason` | why nothing was saved: an event without a mapper, an order without an email |

Things to know about Saleor's side:

- Answer `2xx` whenever `handle` returns, also when nothing was saved: sending the same
  payload again would not change the outcome.
- Saleor sends a webhook again (up to five more times, with a growing pause) after a `5xx`
  answer or no answer. It does **not** try again after a `3xx` or `4xx` answer.
- Saleor waits about 20 seconds for the answer. Give the NewsMAN client a `timeout` below
  that, as above, or put the work on a queue and answer at once.
- Pass the body to `handle` exactly as it arrived. A body that was decoded and encoded again
  no longer matches its signature.

### How the signature is checked

Saleor signs the body of every webhook with the RSA key of the instance and sends the
signature in the `Saleor-Signature` header (a JSON Web Signature with a detached payload,
RS256). The public keys are published at `<saleor>/.well-known/jwks.json`.

With `saleor_url`, `SaleorWebhook` reads the keys at the first webhook, keeps them, and reads
them again (at most once a minute) when a signature names a key it does not have, which is
what happens after the key of the instance is changed. The address comes from your settings;
the `Saleor-Api-Url` header of the request is never trusted for this.

The other ways to say how the signature is checked:

```python
SaleorWebhook(newsman, list_id, jwks=my_cached_key_set)  # you read and keep the keys
SaleorWebhook(newsman, list_id, secret_key="...")  # webhooks made with a secretKey
```

The check itself is also a function of its own. It needs only Python's standard library:

```python
from newsman_bridge_saleor import fetch_jwks, is_signature_valid

jwks = fetch_jwks("https://shop.example.org/graphql/")  # once; keep the answer
if not is_signature_valid(body, headers.get("Saleor-Signature"), jwks=jwks):
    ...  # answer 401
```

## 3. Or use the mappers yourself

```python
import json
from decimal import Decimal

from newsman.orders import OrderSync
from newsman_bridge_saleor import to_order, to_subscriber

payload = json.loads(body, parse_float=Decimal)  # amounts stay exact

OrderSync(newsman).save_order(list_id, to_order(payload))
newsman.subscriber.save_subscribe(list_id=list_id, ip="0.0.0.0", **to_subscriber(payload))
```

Both take the payload of a webhook (`{"order": {...}}`, `{"user": {...}}`) or the order or
the customer itself, as any GraphQL query with the same fields returns it: put
`ORDER_FRAGMENT` in a query of your own to send the orders the shop already has, with
`OrderSync.save_orders`.

What `to_order` sends:

| NewsMAN field | From the Saleor order |
| --- | --- |
| `order_no` | `number` |
| `email` | `userEmail` (Saleor fills it in for guests too), else the email of the account |
| `firstname`, `lastname` | the customer account; when it has no name (or there is no account) the billing address, then the shipping address |
| `phone` | the shipping address, else the billing address |
| `status` | `status` in lower case: `unfulfilled`, `fulfilled`, `canceled`, ... |
| `created_at` | `created`, in UTC; pass `tz=ZoneInfo("Europe/Bucharest")` to send the time your shop shows |
| `products[].id` | the id of the product, as the GraphQL API gives it (`UHJvZHVjdDoxMzQ=`) |
| `products[].variation_code` | the SKU of the variant bought; the id of the variant when it has no SKU |
| `products[].price` | the price of one piece with tax, before discounts |
| `products[].quantity` | `quantity` |
| `discount` | what promotions, vouchers and manual discounts took off the lines, with tax |
| `discount_code` | `voucherCode` |
| `shipping` | the shipping price with tax, after a shipping voucher |
| `total`, `currency` | the total with tax |

So the products, minus the discount, plus the shipping, give the total. All amounts are the
gross ones and are passed on with the digits Saleor wrote, without float arithmetic.

- `to_order(payload, use_sku=True)` sends the SKU of the variant as the product id, with no
  variation code. Use the same ids as the product feed and the tracking script of the shop.
- A line whose variant was deleted in the meantime is sent with its SKU as the id.
- The result is a plain dict: change it before sending it when your shop needs something
  else (`order["status"] = "paid"`).
- An order without an email, a total or a product raises `newsman.InvalidArgumentError`
  (`SaleorWebhook` reports it in `result.reason` instead).

`to_subscriber` gives `{"email": ..., "firstname": ..., "lastname": ...}` from a customer, or
from the buyer of an order.

## Not included

- An async receiver. `SaleorWebhook` uses the blocking client; in an async framework call
  `handle` in a worker thread (FastAPI and Starlette: `run_in_threadpool`), or use the
  mappers with `AsyncNewsman` and `AsyncOrderSync`.
- The app itself: the manifest, the installation, and the tracking script of the storefront
  (see `newsman.tracking` in the SDK for that one).
