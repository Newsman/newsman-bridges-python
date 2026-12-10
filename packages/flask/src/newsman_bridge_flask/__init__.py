"""NewsMAN for Flask.

    from flask import Flask
    from newsman_bridge_flask import FlaskNewsman

    app = Flask(__name__)
    app.config["NEWSMAN_TOKEN"] = os.environ["NEWSMAN_API_TOKEN"]
    newsman = FlaskNewsman(app)            # or: newsman = FlaskNewsman(); newsman.init_app(app)

    @app.get("/lists")
    def lists():
        return newsman.client.list.all()

Configuration keys (``app.config``):

==============================  ===============================================================
``NEWSMAN_TOKEN``               The API key, "<user id>-<API key>" (or ``NEWSMAN_USER_ID`` and
                                ``NEWSMAN_API_KEY``)
``NEWSMAN_LIST_ID``             The list transactional email is sent through
``NEWSMAN_ACCOUNT_ID``          The SMTP account of that list, when NewsMAN needs it named
``NEWSMAN_REMARKETING_ID``      The remarketing id, for the tracking script
``NEWSMAN_WEBHOOK_SECRET``      A long random text; with it the webhook route exists
``NEWSMAN_WEBHOOK_PATH``        Where the route is; default "/newsman/webhook"
``NEWSMAN_ENDPOINT``            The API address, when it is not the usual one
``NEWSMAN_TIMEOUT``             Seconds one call may take
``NEWSMAN_MAX_RETRIES``         How many times a failed call is tried again
``NEWSMAN_RETRY_DELAY``         Seconds before the first retry
``NEWSMAN_WAIT_ON_RATE_LIMIT``  Wait and try again when NewsMAN says the limit was reached
``NEWSMAN_TEXT_PROTECTION``     False switches the text protection of the SDK off
``NEWSMAN_RATE_LIMITER``        An object that paces the calls (``newsman.InMemoryRateLimiter``)
``NEWSMAN_TRANSPORT``           An object that sends the calls (``newsman.testing.MockApi``)
==============================  ===============================================================
"""

from __future__ import annotations

from typing import Any

from blinker import Namespace
from flask import Blueprint, Flask, abort, current_app, jsonify, request
from flask.typing import ResponseReturnValue
from jinja2 import Undefined
from markupsafe import Markup
from newsman import InvalidArgumentError, Newsman
from newsman.email import TransactionalMailer
from newsman.tracking import TrackingScript
from newsman.webhook import is_webhook_secret_valid, webhook_events_from_form

from ._version import __version__

__all__ = ["FlaskNewsman", "__version__", "webhook_received"]

_signals = Namespace()

#: Sent once for every event NewsMAN posts to the webhook route. The sender is the application.
#:
#:     @webhook_received.connect_via(app)
#:     def on_newsman_event(sender, event, **extra):
#:         if event.should_stop_sending:      # unsubscribe, spam complaint, hard bounce
#:             ...
webhook_received = _signals.signal("newsman-webhook-received")

_KEY = "newsman"


class _State:
    """What the extension keeps for one application."""

    def __init__(self, app: Flask) -> None:
        self.app = app
        self.client: Newsman | None = None

    def options(self) -> dict[str, Any]:
        config = self.app.config
        token = config.get("NEWSMAN_TOKEN")
        user_id, api_key = config.get("NEWSMAN_USER_ID"), config.get("NEWSMAN_API_KEY")
        if not token and not (user_id and api_key):
            raise RuntimeError(
                "NewsMAN is not configured: set NEWSMAN_TOKEN (or NEWSMAN_USER_ID and "
                "NEWSMAN_API_KEY) in the configuration of the application."
            )
        options: dict[str, Any] = {
            "user_agent_suffix": f"newsman-bridge-flask/{__version__}",
            "text_protection": bool(config.get("NEWSMAN_TEXT_PROTECTION", True)),
            "wait_on_rate_limit": bool(config.get("NEWSMAN_WAIT_ON_RATE_LIMIT", False)),
        }
        if token:
            options["token"] = token
        else:
            options["user_id"] = user_id
            options["api_key"] = api_key
        for name in ("endpoint", "timeout", "max_retries", "retry_delay", "rate_limiter"):
            value = config.get(f"NEWSMAN_{name.upper()}")
            if value is not None:
                options[name] = value
        if config.get("NEWSMAN_TRANSPORT") is not None:
            options["transport"] = config["NEWSMAN_TRANSPORT"]

        return options


class FlaskNewsman:
    """The extension. One object serves every application it was initialised with.

    :param app: The application; without it call :meth:`init_app` later (the application
        factory pattern)
    """

    def __init__(self, app: Flask | None = None) -> None:
        if app is not None:
            self.init_app(app)

    def init_app(self, app: Flask) -> None:
        """Connects the extension to an application.

        Adds ``newsman_tracking()`` to the templates, the ``flask newsman`` command and, when
        ``NEWSMAN_WEBHOOK_SECRET`` is set, the webhook route. The client is made at its first
        use, so an application without a token starts (and fails with a clear message when
        NewsMAN is first used).
        """
        if _KEY in app.extensions:
            raise RuntimeError("The NewsMAN extension is already set up for this application.")
        app.extensions[_KEY] = _State(app)
        app.jinja_env.globals.setdefault("newsman_tracking", self._render_tracking)
        # "flask newsman ...": the command line tool of the SDK, on this application's account.
        from .cli import command

        app.cli.add_command(command)

        secret = app.config.get("NEWSMAN_WEBHOOK_SECRET")
        if isinstance(secret, str) and secret != "":
            path = "/" + str(app.config.get("NEWSMAN_WEBHOOK_PATH", "/newsman/webhook")).strip("/")
            blueprint = Blueprint("newsman", __name__)
            blueprint.add_url_rule(
                f"{path}/<secret>",
                "webhook",
                _webhook,
                methods=["POST"],
                provide_automatic_options=False,
            )
            app.register_blueprint(blueprint)

    @property
    def client(self) -> Newsman:
        """The NewsMAN client of the current application: one per application, shared by its
        threads.

        :raises RuntimeError: Outside an application context, or when the application has no
            token
        """
        state = _state()
        if state.client is None:
            state.client = Newsman(**state.options())

        return state.client

    @property
    def mailer(self) -> TransactionalMailer:
        """Sends transactional email through ``NEWSMAN_LIST_ID`` (and ``NEWSMAN_ACCOUNT_ID``).

            newsman.mailer.send({"from": "shop@example.org", "to": "john@example.org",
                                 "subject": "Your order", "html": "<p>Thank you.</p>"})

        :raises RuntimeError: When the application has no ``NEWSMAN_LIST_ID``
        """
        config = current_app.config
        list_id = config.get("NEWSMAN_LIST_ID")
        if list_id is None or list_id == "":
            raise RuntimeError("Sending email through NewsMAN needs NEWSMAN_LIST_ID.")
        account_id = config.get("NEWSMAN_ACCOUNT_ID")

        return TransactionalMailer(
            self.client, list_id=list_id, account_id=str(account_id) if account_id else None
        )

    def tracking_script(self) -> TrackingScript:
        """A tracking script for ``NEWSMAN_REMARKETING_ID``, to add the events of a page to.

            script = newsman.tracking_script().purchase(order, products)
            return render_template("thanks.html", newsman_script=script)

            {# the template #}
            {{ newsman_tracking(newsman_script) }}

        :raises RuntimeError: When the application has no ``NEWSMAN_REMARKETING_ID``
        """
        remarketing_id = current_app.config.get("NEWSMAN_REMARKETING_ID")
        if not remarketing_id:
            raise RuntimeError(
                "The tracking script needs NEWSMAN_REMARKETING_ID: the id from the NewsMAN "
                "account, Settings > Remarketing."
            )

        return TrackingScript(str(remarketing_id))

    def close(self, app: Flask | None = None) -> None:
        """Closes the connections of the client of an application (the current one by default)."""
        state = _state(app)
        if state.client is not None:
            state.client.close()
            state.client = None

    def _render_tracking(self, script: object = None, nonce: str | None = None) -> Markup:
        """``{{ newsman_tracking() }}`` in a template: put it before ``</body>``.

        :param script: A script the view prepared; without it, the loader and the page view
        :param nonce: The nonce of the page's Content Security Policy, when it has one
        """
        # A layout shared by every page names a variable only some views set: Jinja gives
        # its "undefined" object for it.
        if script is None or isinstance(script, Undefined):
            if not current_app.config.get("NEWSMAN_REMARKETING_ID"):
                return Markup("")
            script = self.tracking_script()
        elif not isinstance(script, TrackingScript):
            raise TypeError(
                "newsman_tracking() takes a newsman.tracking.TrackingScript, or nothing."
            )
        if nonce:
            script.nonce(str(nonce))

        # The script encodes every value it prints for use inside a script element.
        return Markup(script.render())  # noqa: S704


def _state(app: Flask | None = None) -> _State:
    target: Flask = app if app is not None else current_app
    state = target.extensions.get(_KEY)
    if not isinstance(state, _State):
        raise RuntimeError(
            "The NewsMAN extension is not set up for this application: call "
            "FlaskNewsman(app) or init_app(app)."
        )

    return state


def _webhook(secret: str) -> ResponseReturnValue:
    # NewsMAN does not sign its calls: the secret in the URL is what proves where they come from.
    expected = current_app.config.get("NEWSMAN_WEBHOOK_SECRET")
    if not is_webhook_secret_valid(expected if isinstance(expected, str) else "", secret):
        abort(404)
    try:
        events = webhook_events_from_form(request.form)
    except InvalidArgumentError:
        return jsonify(error="The events cannot be read"), 400
    app = current_app._get_current_object()  # type: ignore[attr-defined]
    for event in events:
        webhook_received.send(app, event=event)

    return jsonify(received=len(events))
