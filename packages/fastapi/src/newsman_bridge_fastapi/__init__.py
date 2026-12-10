"""NewsMAN for FastAPI and Starlette.

    from typing import Annotated
    from fastapi import Depends, FastAPI
    from newsman import AsyncNewsman
    from newsman_bridge_fastapi import NewsmanBridge

    newsman = NewsmanBridge.from_env()                 # NEWSMAN_API_TOKEN, NEWSMAN_LIST_ID, ...
    app = FastAPI(lifespan=newsman.lifespan)
    Client = Annotated[AsyncNewsman, Depends(newsman.client)]

    @app.get("/lists")
    async def lists(client: Client):
        return await client.list.all()

The package uses only Starlette, which FastAPI is built on: everything here works in a plain
Starlette application too (``await newsman.client()`` in place of ``Depends``).
"""

from __future__ import annotations

import inspect
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

from newsman import AsyncNewsman, InvalidArgumentError
from newsman.email import AsyncTransactionalMailer
from newsman.tracking import TrackingScript
from newsman.types import SendResult
from newsman.webhook import WebhookEvent, is_webhook_secret_valid, webhook_events_from_asgi
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ._version import __version__

__all__ = ["NewsmanBridge", "__version__"]

#: What a webhook handler looks like: it gets one event; it may be an ``async def``.
WebhookHandler = Callable[[WebhookEvent], "Awaitable[None] | None"]

_ENV = {
    "token": "NEWSMAN_API_TOKEN",
    "user_id": "NEWSMAN_USER_ID",
    "api_key": "NEWSMAN_API_KEY",
    "list_id": "NEWSMAN_LIST_ID",
    "account_id": "NEWSMAN_ACCOUNT_ID",
    "remarketing_id": "NEWSMAN_REMARKETING_ID",
    "webhook_secret": "NEWSMAN_WEBHOOK_SECRET",
    "endpoint": "NEWSMAN_API_ENDPOINT",
}


class NewsmanBridge:
    """The NewsMAN account of an application, and the pieces an ASGI application needs.

    :param token: The API key, "<user id>-<API key>" (or ``user_id`` and ``api_key``)
    :param list_id: The list transactional email is sent through
    :param account_id: The SMTP account of that list, when NewsMAN needs it named
    :param remarketing_id: The remarketing id, for the tracking script
    :param webhook_secret: A long random text the webhook URL carries
    :param client_options: Any other option of ``newsman.AsyncNewsman``: ``endpoint``,
        ``timeout``, ``max_retries``, ``retry_delay``, ``wait_on_rate_limit``,
        ``text_protection``, ``rate_limiter``, ``transport``, ``logger``
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        user_id: str | int | None = None,
        api_key: str | None = None,
        list_id: int | str | None = None,
        account_id: str | None = None,
        remarketing_id: str | None = None,
        webhook_secret: str | None = None,
        **client_options: Any,
    ) -> None:
        self.list_id = list_id
        self.account_id = account_id
        self.remarketing_id = remarketing_id
        self._webhook_secret = webhook_secret
        self._options: dict[str, Any] = {
            "user_agent_suffix": f"newsman-bridge-fastapi/{__version__}",
            **client_options,
        }
        if token:
            self._options["token"] = token
        elif user_id and api_key:
            self._options["user_id"] = user_id
            self._options["api_key"] = api_key
        self._configured = bool(token or (user_id and api_key))
        self._client: AsyncNewsman | None = None

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None, **client_options: Any
    ) -> NewsmanBridge:
        """Reads the account from the environment.

        ``NEWSMAN_API_TOKEN`` (or ``NEWSMAN_USER_ID`` and ``NEWSMAN_API_KEY``),
        ``NEWSMAN_LIST_ID``, ``NEWSMAN_ACCOUNT_ID``, ``NEWSMAN_REMARKETING_ID``,
        ``NEWSMAN_WEBHOOK_SECRET``, ``NEWSMAN_API_ENDPOINT``. A variable that is not set, or
        is empty, is left out.

        :param environ: Where to read from; default ``os.environ``
        :param client_options: As for the constructor; they win over the environment
        """
        source = os.environ if environ is None else environ
        found = {name: source.get(variable, "").strip() for name, variable in _ENV.items()}
        given: dict[str, Any] = {name: value for name, value in found.items() if value != ""}
        given.update(client_options)

        return cls(**given)

    def __repr__(self) -> str:
        return f"NewsmanBridge(list_id={self.list_id!r})"

    async def client(self) -> AsyncNewsman:
        """The async client of the application: one, shared, made at its first use.

        A FastAPI dependency (``Depends(newsman.client)``); in Starlette ``await
        newsman.client()``.

        :raises RuntimeError: When the bridge was given no token
        """
        if self._client is None:
            if not self._configured:
                raise RuntimeError(
                    "NewsMAN is not configured: give NewsmanBridge a token (or a user_id and "
                    "an api_key), or set NEWSMAN_API_TOKEN for NewsmanBridge.from_env()."
                )
            self._client = AsyncNewsman(**self._options)

        return self._client

    async def mailer(self) -> AsyncTransactionalMailer:
        """Sends transactional email through the list of the bridge. A dependency too.

        :raises RuntimeError: When the bridge has no ``list_id``
        """
        if self.list_id is None or self.list_id == "":
            raise RuntimeError(
                "Sending email through NewsMAN needs a list: give NewsmanBridge a list_id "
                "(NEWSMAN_LIST_ID)."
            )

        return AsyncTransactionalMailer(
            await self.client(), list_id=self.list_id, account_id=self.account_id or None
        )

    async def send_email(self, email: Any) -> list[SendResult]:
        """Sends one transactional email, given as a dict (see ``newsman.email``).

        Made to be handed to the background tasks, so the answer of the page does not wait
        for NewsMAN::

            @app.post("/orders")
            async def place(order: Order, background: BackgroundTasks):
                background.add_task(newsman.send_email, {"from": ..., "to": ..., ...})
        """
        mailer = await self.mailer()

        return await mailer.send(email)

    def tracking_script(self, nonce: str | None = None) -> TrackingScript:
        """A tracking script for the remarketing id of the bridge.

            html = newsman.tracking_script().view_product({...}).render()

        :param nonce: The nonce of the page's Content Security Policy, when it has one
        :raises RuntimeError: When the bridge has no ``remarketing_id``
        """
        if not self.remarketing_id:
            raise RuntimeError(
                "The tracking script needs a remarketing_id (NEWSMAN_REMARKETING_ID): the id "
                "from the NewsMAN account, Settings > Remarketing."
            )
        script = TrackingScript(self.remarketing_id)
        if nonce:
            script.nonce(nonce)

        return script

    @asynccontextmanager
    async def lifespan(self, app: Any = None) -> AsyncIterator[None]:
        """Closes the client when the application stops.

            app = FastAPI(lifespan=newsman.lifespan)

        In an application that has a lifespan of its own::

            @asynccontextmanager
            async def lifespan(app):
                async with newsman.lifespan(app):
                    yield
        """
        try:
            yield
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        """Closes the connections of the client. The bridge can be used again after it."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def webhook_route(
        self,
        handler: WebhookHandler,
        *,
        path: str = "/newsman/webhook/{secret}",
        name: str = "newsman_webhook",
        max_bytes: int = 5_000_000,
    ) -> Route:
        """The route NewsMAN posts the events of a list to.

            async def on_event(event):
                if event.should_stop_sending:      # unsubscribe, spam complaint, hard bounce
                    ...

            app.router.routes.append(newsman.webhook_route(on_event))      # FastAPI, Starlette
            # or, building a Starlette application:
            app = Starlette(routes=[newsman.webhook_route(on_event)])

        NewsMAN does not sign its calls: the secret in the URL is what proves where they come
        from. Without a ``webhook_secret`` the route answers 404 to everything.

        :param handler: Called once for every event, in order; a plain function or an
            ``async def``. An error it raises is answered 500, as any error of the application.
        :param path: The path; it must have the ``{secret}`` part
        :param name: The name of the route, for ``url_path_for``
        :param max_bytes: The largest request body read
        """
        if "{secret}" not in path:
            raise ValueError('The path of the webhook route must have the "{secret}" part.')

        async def endpoint(request: Request) -> Response:
            given = request.path_params.get("secret")
            if not is_webhook_secret_valid(self._webhook_secret or "", given):
                return JSONResponse({"error": "Not found"}, status_code=404)
            try:
                events = await webhook_events_from_asgi(
                    request.scope, request.receive, max_bytes=max_bytes
                )
            except InvalidArgumentError:
                return JSONResponse({"error": "The events cannot be read"}, status_code=400)
            for event in events:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result

            return JSONResponse({"received": len(events)})

        # Kept out of the generated API description: the URL carries a secret.
        return Route(path, endpoint, methods=["POST"], name=name, include_in_schema=False)
