# NewsMAN for Flask

Use [NewsMAN](https://www.newsman.com) from a Flask application: the API client from your
configuration, transactional email, a route for NewsMAN's webhooks, the remarketing tracking
script in your templates, and a `flask newsman` command.

Built on the NewsMAN Python SDK (`newsman-sdk`).

- Python 3.10 or newer
- Flask 3.0 or newer

## Install

```bash
pip install newsman-bridge-flask
```

```python
import os

from flask import Flask
from newsman_bridge_flask import FlaskNewsman

app = Flask(__name__)
app.config["NEWSMAN_TOKEN"] = os.environ["NEWSMAN_API_TOKEN"]
newsman = FlaskNewsman(app)


@app.get("/lists")
def lists():
    return newsman.client.list.all()
```

With an application factory:

```python
newsman = FlaskNewsman()


def create_app():
    app = Flask(__name__)
    app.config.from_prefixed_env()  # FLASK_NEWSMAN_TOKEN=... in the environment
    newsman.init_app(app)
    return app
```

The token is the API key of your NewsMAN account, written as `<user id>-<api key>`. Keep it
out of the code.

## Configuration

| Key | What it is |
|---|---|
| `NEWSMAN_TOKEN` | The API key, `<user id>-<api key>` |
| `NEWSMAN_USER_ID`, `NEWSMAN_API_KEY` | The same, given apart |
| `NEWSMAN_LIST_ID` | The list transactional email is sent through |
| `NEWSMAN_ACCOUNT_ID` | The SMTP account of that list, when NewsMAN needs it named |
| `NEWSMAN_REMARKETING_ID` | The remarketing id, for the tracking script |
| `NEWSMAN_WEBHOOK_SECRET` | A long random text; with it the webhook route exists |
| `NEWSMAN_WEBHOOK_PATH` | Where the route is; default `/newsman/webhook` |
| `NEWSMAN_ENDPOINT` | Another API address (rarely needed) |
| `NEWSMAN_TIMEOUT` | Seconds one call may take |
| `NEWSMAN_MAX_RETRIES`, `NEWSMAN_RETRY_DELAY` | How many times a failed call is tried again, and the seconds before the first retry |
| `NEWSMAN_WAIT_ON_RATE_LIMIT` | Wait and try again when NewsMAN says the rate limit was reached |
| `NEWSMAN_TEXT_PROTECTION` | `False` switches the text protection of the SDK off |
| `NEWSMAN_RATE_LIMITER` | An object that paces the calls (`newsman.InMemoryRateLimiter`) |
| `NEWSMAN_TRANSPORT` | An object that sends the calls (for tests) |

The client is made at its first use, one per application. An application without a token
starts normally; the error comes when NewsMAN is first used.

## Transactional email

```python
@app.post("/welcome")
def welcome():
    results = newsman.mailer.send(
        {
            "from": "shop@example.com",
            "to": "john@example.com",
            "subject": "Welcome",
            "html": "<p>Hello.</p>",
        }
    )
    return {"send_id": results[0]["send_id"]}
```

`newsman.mailer` sends through `NEWSMAN_LIST_ID` (and `NEWSMAN_ACCOUNT_ID`). It is the
`TransactionalMailer` of the SDK: attachments, inline images, templates and ready-made MIME
messages are described in the SDK guide.

## Webhooks

NewsMAN can call your application when something happens on a list (a subscribe, an
unsubscribe, a bounce, ...). Set `NEWSMAN_WEBHOOK_SECRET` and listen to the signal:

```python
from newsman_bridge_flask import webhook_received


@webhook_received.connect_via(app)
def on_newsman_event(sender, event, **extra):
    if event.should_stop_sending:  # unsubscribe, spam complaint, hard bounce
        stop_emails_for(event.email)
```

The route is `POST /newsman/webhook/<secret>`. Register this URL in NewsMAN, with your secret
at the end:

```
https://shop.example.com/newsman/webhook/<your secret>
```

- NewsMAN does not sign its calls. The secret in the URL is what proves where a call comes
  from, so make it long and random. A wrong secret is answered 404. Without
  `NEWSMAN_WEBHOOK_SECRET` the route does not exist.
- The signal is sent once for every event, in order. The sender is the application.
- `url_for("newsman.webhook", secret=..., _external=True)` gives the URL.

## Tracking script

Set `NEWSMAN_REMARKETING_ID`, then in your base template:

```html
<head>
    ...
    {{ newsman_tracking() }}
</head>
```

This reports a page view. To report more (a product view, a purchase), build the script in
the view and hand it to the template:

```python
@app.get("/thanks/<number>")
def thanks(number):
    order = load_order(number)
    script = newsman.tracking_script().purchase(
        {"id": order.number, "revenue": order.total},
        [
            {"id": line.sku, "name": line.title, "price": line.price, "quantity": line.quantity}
            for line in order.lines
        ],
    )
    return render_template("thanks.html", newsman_script=script)
```

```html
{{ newsman_tracking(newsman_script) }}
```

For a page with a Content Security Policy pass the nonce: `{{ newsman_tracking(nonce=csp_nonce) }}`.

## The command line

```bash
flask newsman doctor      # checks the configuration and the connection
flask newsman lists
flask newsman describe subscriber.saveSubscribe
flask newsman api subscriber.getByEmail --list_id=1000 --email=ana@example.com
flask newsman help
```

It is the `newsman` tool of the SDK, on the account of your application.

## Testing your code

```python
from newsman.testing import MockApi

api = MockApi().reply([{"list_id": 1000}])
app.config.update(TESTING=True, NEWSMAN_TOKEN="1-testkey", NEWSMAN_TRANSPORT=api)

assert app.test_client().get("/lists").json == [{"list_id": 1000}]
assert api.last_request.operation == "list.all"
```

`MockApi` is the fake API of the SDK: it answers what you queue with `reply(...)` and
records the calls.

## License

MIT
