# NewsMAN for FastAPI and Starlette

Use [NewsMAN](https://www.newsman.com) from an async web application: the API client as a
dependency, a route for NewsMAN's webhooks, transactional email in background tasks, and the
remarketing tracking script.

Built on the NewsMAN Python SDK (`newsman-sdk`). The package uses only Starlette, which
FastAPI is built on, so everything here works in a plain Starlette application too.

- Python 3.10 or newer
- Starlette 0.40 or newer, any FastAPI built on it

## Install

```bash
pip install newsman-bridge-fastapi
```

## Start

```python
from typing import Annotated

from fastapi import Depends, FastAPI
from newsman import AsyncNewsman
from newsman_bridge_fastapi import NewsmanBridge

newsman = NewsmanBridge.from_env()
app = FastAPI(lifespan=newsman.lifespan)

Client = Annotated[AsyncNewsman, Depends(newsman.client)]


@app.get("/lists")
async def lists(client: Client):
    return await client.list.all()
```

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
newsman = NewsmanBridge("1234-abcdef...", list_id=1000, timeout=20)
```

Any other option of `newsman.AsyncNewsman` (`timeout`, `max_retries`, `rate_limiter`, ...)
can be passed the same way.

`lifespan` closes the connections when the application stops. If your application already
has a lifespan, use it inside yours:

```python
from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(app):
    async with newsman.lifespan(app):
        yield
```

The client is one object, shared by all requests, made at its first use. An application
without a token starts normally; the error comes at the first use.

## Transactional email

```python
from fastapi import BackgroundTasks


@app.post("/orders")
async def place(background: BackgroundTasks):
    background.add_task(
        newsman.send_email,
        {
            "from": "shop@example.com",
            "to": "john@example.com",
            "subject": "Your order",
            "html": "<p>Thank you.</p>",
        },
    )
    return {"placed": True}
```

The answer of the page does not wait for NewsMAN. For more control ask for the mailer:

```python
from newsman.email import AsyncTransactionalMailer

Mailer = Annotated[AsyncTransactionalMailer, Depends(newsman.mailer)]


@app.post("/welcome")
async def welcome(mailer: Mailer):
    results = await mailer.send({...})
    return {"send_id": results[0]["send_id"]}
```

## Webhooks

NewsMAN can call your application when something happens on a list (a subscribe, an
unsubscribe, a bounce, ...).

```python
from newsman.webhook import WebhookEvent


async def on_event(event: WebhookEvent) -> None:
    if event.should_stop_sending:  # unsubscribe, spam complaint, hard bounce
        await stop_emails_for(event.email)


app.router.routes.append(newsman.webhook_route(on_event))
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
- The route is left out of the generated API description (`/docs`), because its URL carries
  the secret.
- `webhook_route(handler, path="/hooks/{secret}/newsman", max_bytes=5_000_000)` changes the
  path and the largest body read.

In Starlette:

```python
from starlette.applications import Starlette

app = Starlette(routes=[newsman.webhook_route(on_event)], lifespan=newsman.lifespan)
```

## Tracking script

```python
script = newsman.tracking_script(nonce=csp_nonce)
html = script.view_product({"id": "23", "name": "Green tea", "price": 24.99}).render()
```

`render()` gives the `<script>` element to put in the page. `nonce` is for a page with a
Content Security Policy; leave it out otherwise. See the SDK guide for the events (product
views, cart, purchase).

## Testing your code

```python
from fastapi.testclient import TestClient
from newsman.testing import MockApi

api = MockApi().reply([{"list_id": 1000}])
newsman = NewsmanBridge("1-testkey", transport=api.async_transport)
```

`MockApi` is the fake API of the SDK: it answers what you queue with `reply(...)` and
records the calls (`api.last_request`).

## License

MIT
