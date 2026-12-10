# NewsMAN for Litestar

Use [NewsMAN](https://www.newsman.com) from a Litestar application: a plugin that gives your
handlers the API client and the mailer as dependencies, adds a route for NewsMAN's webhooks,
and builds the remarketing tracking script.

Built on the NewsMAN Python SDK (`newsman-sdk`).

- Python 3.10 or newer
- Litestar 2.12 or newer

## Install

```bash
pip install newsman-bridge-litestar
```

## Start

```python
from litestar import Litestar, get
from newsman_bridge_litestar import NewsmanClient, NewsmanPlugin


@get("/lists")
async def lists(newsman: NewsmanClient) -> list[dict]:
    return await newsman.list.all()


app = Litestar([lists], plugins=[NewsmanPlugin.from_env()])
```

Litestar finds a dependency by the name of the parameter: name it `newsman` and give it the
type `NewsmanClient`. The client is one object, shared by all requests, made at its first
use. The plugin closes it when the application stops.

`from_env()` reads the account from the environment:

| Variable | What it is |
|---|---|
| `NEWSMAN_API_TOKEN` | The API key, written as `<user id>-<api key>` |
| `NEWSMAN_USER_ID`, `NEWSMAN_API_KEY` | The same, given apart |
| `NEWSMAN_LIST_ID` | The list transactional email is sent through |
| `NEWSMAN_ACCOUNT_ID` | The SMTP account of that list, when NewsMAN needs it named |
| `NEWSMAN_REMARKETING_ID` | The remarketing id, for the tracking script |
| `NEWSMAN_WEBHOOK_SECRET` | A long random text the webhook URL carries |
| `NEWSMAN_API_ENDPOINT` | Another API address (rarely needed) |

Or give the values yourself:

```python
plugin = NewsmanPlugin("1234-abcdef...", list_id=1000, timeout=20)
```

Any other option of `newsman.AsyncNewsman` (`timeout`, `max_retries`, `rate_limiter`, ...)
can be passed the same way. An application without a token starts normally; the error comes
at the first use.

## Transactional email

Ask for the mailer with a parameter named `newsman_mailer`:

```python
from litestar import post
from newsman_bridge_litestar import NewsmanMailer


@post("/welcome")
async def welcome(newsman_mailer: NewsmanMailer) -> dict:
    results = await newsman_mailer.send(
        {
            "from": "shop@example.com",
            "to": "john@example.com",
            "subject": "Welcome",
            "html": "<p>Hello.</p>",
        }
    )
    return {"send_id": results[0]["send_id"]}
```

Or send after the answer went out, so the page does not wait for NewsMAN:

```python
from litestar import Response
from litestar.background_tasks import BackgroundTask

plugin = NewsmanPlugin.from_env()


@post("/orders")
async def place() -> Response[dict]:
    email = {"from": "...", "to": "...", "subject": "Your order", "html": "..."}
    return Response({"placed": True}, background=BackgroundTask(plugin.send_email, email))
```

## Webhooks

NewsMAN can call your application when something happens on a list (a subscribe, an
unsubscribe, a bounce, ...). Give the plugin a handler and it adds the route:

```python
from newsman.webhook import WebhookEvent


async def on_event(event: WebhookEvent) -> None:
    if event.should_stop_sending:  # unsubscribe, spam complaint, hard bounce
        await stop_emails_for(event.email)


plugin = NewsmanPlugin.from_env(on_webhook=on_event)
```

The route is `POST /newsman/webhook/{secret}`. Register this URL in NewsMAN, with your secret
in place of `{secret}`:

```
https://shop.example.com/newsman/webhook/<your secret>
```

- NewsMAN does not sign its calls. The secret in the URL is what proves where a call comes
  from, so make it long and random. A wrong secret is answered 404, and so is everything
  when no secret is set.
- The handler is called once for every event, in order. It can be a plain function or an
  `async def`.
- The route is left out of the generated API description, because its URL carries the
  secret.
- `webhook_path="/hooks/{secret:str}/newsman"` changes the path (keep the `{secret:str}`
  part); `webhook_max_bytes=` changes the largest body read.

## Tracking script

```python
script = plugin.tracking_script(nonce=csp_nonce)
html = script.view_product({"id": "23", "name": "Green tea", "price": 24.99}).render()
```

`render()` gives the `<script>` element to put in the page. `nonce` is for a page with a
Content Security Policy; leave it out otherwise. See the SDK guide for the events (product
views, cart, purchase).

## Other names for the dependencies

If your application already has a dependency named `newsman`, yours is kept. Give the
plugin's other names:

```python
NewsmanPlugin.from_env(client_key="mailing", mailer_key="mailing_mailer")


@get("/lists")
async def lists(mailing: NewsmanClient) -> list[dict]: ...
```

## Testing your code

```python
from litestar.testing import TestClient
from newsman.testing import MockApi

api = MockApi().reply([{"list_id": 1000}])
plugin = NewsmanPlugin("1-testkey", transport=api.async_transport)

with TestClient(Litestar([lists], plugins=[plugin])) as client:
    assert client.get("/lists").json() == [{"list_id": 1000}]
```

`MockApi` is the fake API of the SDK: it answers what you queue with `reply(...)` and
records the calls (`api.last_request`).

## License

MIT
