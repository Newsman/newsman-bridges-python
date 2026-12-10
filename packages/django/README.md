# NewsMAN for Django

Use [NewsMAN](https://www.newsman.com) from a Django project: the API client from your
settings, Django's email sent through NewsMAN, a view for NewsMAN's webhooks, the remarketing
tracking script as a template tag, a `manage.py newsman` command, and a rate limiter shared
through Django's cache. It also maps django-oscar orders, and works inside Wagtail sites.

Built on the NewsMAN Python SDK (`newsman-sdk`).

- Python 3.10 or newer
- Django 5.2, 6.0 and 6.1

## Install

```bash
pip install newsman-bridge-django
```

```python
# settings.py
import os

INSTALLED_APPS = [
    # ...
    "newsman_bridge_django",
]

NEWSMAN = {
    "TOKEN": os.environ["NEWSMAN_API_TOKEN"],
    "LIST_ID": 1000,
}
```

The token is the API key of your NewsMAN account, written as `<user id>-<api key>`. Keep it
out of the code: read it from the environment, as above.

## The settings

Everything lives in the `NEWSMAN` dict. Only the token is needed to make API calls.

| Key | What it is |
|---|---|
| `TOKEN` | The API key, `<user id>-<api key>` |
| `USER_ID`, `API_KEY` | The same, given apart |
| `LIST_ID` | The list transactional email is sent through |
| `ACCOUNT_ID` | The SMTP account of that list, when NewsMAN needs it named |
| `REMARKETING_ID` | The remarketing id, for the tracking script |
| `WEBHOOK_SECRET` | A long random text the webhook URL carries |
| `ENDPOINT` | Another API address (rarely needed) |
| `TIMEOUT` | Seconds one call may take |
| `MAX_RETRIES`, `RETRY_DELAY` | How many times a failed call is tried again, and the seconds before the first retry |
| `WAIT_ON_RATE_LIMIT` | Wait and try again when NewsMAN says the rate limit was reached |
| `TEXT_PROTECTION` | `False` switches the text protection of the SDK off |
| `RATE_LIMITER` | `"cache"`, a limiter object, or the dotted path of one (see below) |
| `RATE_LIMITER_CACHE` | The cache alias the `"cache"` limiter uses; default `"default"` |
| `TRANSPORT`, `ASYNC_TRANSPORT` | An object that sends the calls (for tests) |

A key the bridge does not know is refused when the settings are read, so a typing mistake
does not go unnoticed.

## The client

```python
from newsman_bridge_django import get_client

lists = get_client().list.all()
get_client().subscriber.save_subscribe(list_id=1000, email="ana@example.com", ip="203.0.113.7")
```

`get_client()` gives one client for the process, made from the settings at its first use.

In async views use the async client (needs `pip install "newsman-sdk[async]"`):

```python
from newsman_bridge_django import get_async_client


async def lists(request):
    async with get_async_client() as newsman:
        return JsonResponse(await newsman.list.all(), safe=False)
```

## Email through NewsMAN

Django 6.1 and newer:

```python
MAILERS = {
    "default": {"BACKEND": "newsman_bridge_django.mail.EmailBackend"},
}
```

Django 5.2 and 6.0:

```python
EMAIL_BACKEND = "newsman_bridge_django.mail.EmailBackend"
```

Everything Django sends then goes through the NewsMAN transactional API: `send_mail()`,
`EmailMessage`, `EmailMultiAlternatives` with its attachments and headers, the password reset
email, the error emails to the admins. `LIST_ID` must be set.

To send only some messages through NewsMAN, keep your default mailer and add a second one:

```python
MAILERS = {
    "default": {"BACKEND": "django.core.mail.backends.smtp.EmailBackend"},
    "newsman": {
        "BACKEND": "newsman_bridge_django.mail.EmailBackend",
        # "OPTIONS": {"list_id": 2000, "account_id": "..."},   # default: the NEWSMAN setting
    },
}
```

```python
from django.core import mail
from django.core.mail import EmailMultiAlternatives

mailer = mail.mailers["newsman"]
message = EmailMultiAlternatives(
    "Your order", "Thank you.", "shop@example.com", ["john@example.com"], connection=mailer
)
message.attach_alternative("<p>Thank you.</p>", "text/html")
message.send()

send_id = mailer.last_results[0][0]["send_id"]
```

`last_results` holds what NewsMAN answered for the last send: one list per message, one
result per recipient. Django makes a new mailer object every time you write
`mail.mailers["newsman"]`, so keep the object you sent with in a variable, as above.

## Webhooks

NewsMAN can call your project when something happens on a list (a subscribe, an unsubscribe,
a bounce, ...).

```python
# urls.py
urlpatterns = [
    path("newsman/", include("newsman_bridge_django.urls")),
]
```

```python
# anywhere that is imported at start, for example the ready() of an app
from django.dispatch import receiver
from newsman_bridge_django.signals import webhook_received


@receiver(webhook_received)
def on_newsman_event(sender, event, request, **kwargs):
    if event.should_stop_sending:  # unsubscribe, spam complaint, hard bounce
        Customer.objects.filter(email=event.email).update(newsletter=False)
```

The view is `POST /newsman/webhook/<secret>`. Set `WEBHOOK_SECRET` and register the URL in
NewsMAN:

```python
reverse("newsman:webhook", args=[settings.NEWSMAN["WEBHOOK_SECRET"]])
```

- NewsMAN does not sign its calls. The secret in the URL is what proves where a call comes
  from, so make it long and random. A wrong secret is answered 404, and so is everything
  when no secret is set.
- The signal is sent once for every event, in order.
- The view needs no CSRF token.

## Tracking script

Set `REMARKETING_ID`, then in your base template:

```html
{% load newsman %}
<head>
    ...
    {% newsman_tracking %}
</head>
```

This reports a page view. To report more (a product view, a purchase), build the script in
the view and hand it to the tag:

```python
from newsman_bridge_django.tracking import tracking_script


def thanks(request, order):
    script = tracking_script(request).purchase(
        {"id": order.number, "revenue": order.total},
        [
            {"id": line.sku, "name": line.title, "price": line.price, "quantity": line.quantity}
            for line in order.lines.all()
        ],
    )
    return render(request, "thanks.html", {"newsman_script": script})
```

```html
{% newsman_tracking newsman_script %}
```

With a Content Security Policy that uses nonces (Django's own, from Django 6.0, or
django-csp), the script carries the nonce of the request by itself.

## The command line

```bash
python manage.py newsman doctor      # checks the settings and the connection
python manage.py newsman lists
python manage.py newsman describe subscriber.saveSubscribe
python manage.py newsman api subscriber.getByEmail --list_id=1000 --email=ana@example.com
python manage.py newsman help
```

It is the `newsman` tool of the SDK, on the account of your settings. From code:
`call_command("newsman", "lists", "--json")`.

## A rate limit shared by all processes

NewsMAN limits how many calls an account makes per minute. The SDK can pace the calls so the
limit is never reached, but its built-in limiter counts the calls of one process, and a
Django project usually runs several. Keep the count in Django's cache instead:

```python
NEWSMAN = {
    # ...
    "RATE_LIMITER": "cache",
    "RATE_LIMITER_CACHE": "default",
}
```

Use a cache that counts atomically: Redis or Memcached. The database cache, the file cache
and the local-memory cache do not, so with them the limit can be passed.

## django-oscar

```python
from newsman.orders import OrderSync
from newsman_bridge_django import get_client
from newsman_bridge_django.oscar import to_order, to_subscriber

OrderSync(get_client()).save_order(1000, to_order(order))
get_client().subscriber.save_subscribe(list_id=1000, ip="0.0.0.0", **to_subscriber(order))
```

- `to_order(order)` gives the order in the shape NewsMAN remarketing takes: number, buyer,
  totals with tax, shipping, discount and voucher code, the lines. A variant is sent with
  the id of its parent product and its own UPC as the variation code. `use_sku=True` sends
  the partner SKU in place of the product id.
- `to_subscriber(source)` takes an order or a user and gives `email`, `firstname`,
  `lastname`.
- The functions only read the objects they are given. The package does not require
  django-oscar. Load what they read in one go:

```python
Order.objects.select_related("user", "billing_address", "shipping_address").prefetch_related(
    "lines__product", "discounts", "surcharges"
)
```

## Wagtail

Nothing special is needed: add the app, put `{% newsman_tracking %}` in your base template,
and include the bridge's URLs before Wagtail's catch-all `path("", include(wagtail_urls))`.

## Testing your code

Give the settings the fake API of the SDK:

```python
from django.test import override_settings
from newsman.testing import MockApi

api = MockApi().reply([{"list_id": 1000}])
with override_settings(NEWSMAN={"TOKEN": "1-testkey", "TRANSPORT": api}):
    ...
assert api.last_request.operation == "list.all"
```

`MockApi` answers what you queue with `reply(...)` and records the calls. The client is made
again when the `NEWSMAN` setting changes.

## License

MIT
