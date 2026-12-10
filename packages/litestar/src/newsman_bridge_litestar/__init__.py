"""NewsMAN for Litestar.

    from litestar import Litestar, get
    from newsman_bridge_litestar import NewsmanClient, NewsmanPlugin

    @get("/lists")
    async def lists(newsman: NewsmanClient) -> list[dict]:
        return await newsman.list.all()

    app = Litestar([lists], plugins=[NewsmanPlugin.from_env()])   # NEWSMAN_API_TOKEN, ...

The plugin gives every handler the dependencies ``newsman`` (the async client, type
``NewsmanClient``) and ``newsman_mailer`` (transactional email, type ``NewsmanMailer``), closes
the client when the application stops, and adds the webhook route when it is given a handler
for the events. Litestar finds a dependency by the name of the parameter.
"""

from __future__ import annotations

import inspect
import os
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from litestar import Request, Response, post
from litestar.config.app import AppConfig
from litestar.di import Provide
from litestar.plugins import InitPluginProtocol
from newsman import AsyncNewsman, InvalidArgumentError
from newsman.email import AsyncTransactionalMailer
from newsman.tracking import TrackingScript
from newsman.types import SendResult
from newsman.webhook import WebhookEvent, is_webhook_secret_valid, webhook_events_from_asgi

from ._version import __version__

__all__ = ["NewsmanClient", "NewsmanMailer", "NewsmanPlugin", "__version__"]

if TYPE_CHECKING:
    from typing import TypeAlias

    NewsmanClient: TypeAlias = AsyncNewsman
    NewsmanMailer: TypeAlias = AsyncTransactionalMailer
else:
    try:
        # Litestar 2.23 and above: a dependency is marked as one (the only way in Litestar 3).
        from litestar.di import NamedDependency

        #: The type of a handler parameter named "newsman": the async client.
        NewsmanClient = NamedDependency[AsyncNewsman]
        #: The type of a handler parameter named "newsman_mailer": transactional email.
        NewsmanMailer = NamedDependency[AsyncTransactionalMailer]
    except ImportError:
        NewsmanClient = AsyncNewsman
        NewsmanMailer = AsyncTransactionalMailer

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


class NewsmanPlugin(InitPluginProtocol):
    """The NewsMAN account of a Litestar application.

    :param token: The API key, "<user id>-<API key>" (or ``user_id`` and ``api_key``)
    :param list_id: The list transactional email is sent through
    :param account_id: The SMTP account of that list, when NewsMAN needs it named
    :param remarketing_id: The remarketing id, for the tracking script
    :param webhook_secret: A long random text the webhook URL carries
    :param on_webhook: Called once for every event NewsMAN posts, in order; a plain function
        or an ``async def``. Giving it adds the webhook route.
    :param webhook_path: The path of that route; it must have the ``{secret:str}`` part
    :param webhook_max_bytes: The largest webhook request body read
    :param client_key: The name of the client dependency. Default "newsman".
    :param mailer_key: The name of the mailer dependency. Default "newsman_mailer".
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
        on_webhook: WebhookHandler | None = None,
        webhook_path: str = "/newsman/webhook/{secret:str}",
        webhook_max_bytes: int = 5_000_000,
        client_key: str = "newsman",
        mailer_key: str = "newsman_mailer",
        **client_options: Any,
    ) -> None:
        if "{secret:str}" not in webhook_path:
            raise ValueError('The path of the webhook route must have the "{secret:str}" part.')
        self.list_id = list_id
        self.account_id = account_id
        self.remarketing_id = remarketing_id
        self._webhook_secret = webhook_secret
        self._on_webhook = on_webhook
        self._webhook_path = webhook_path
        self._webhook_max_bytes = webhook_max_bytes
        self._client_key = client_key
        self._mailer_key = mailer_key
        self._options: dict[str, Any] = {
            "user_agent_suffix": f"newsman-bridge-litestar/{__version__}",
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
    def from_env(cls, environ: Mapping[str, str] | None = None, **options: Any) -> NewsmanPlugin:
        """Reads the account from the environment.

        ``NEWSMAN_API_TOKEN`` (or ``NEWSMAN_USER_ID`` and ``NEWSMAN_API_KEY``),
        ``NEWSMAN_LIST_ID``, ``NEWSMAN_ACCOUNT_ID``, ``NEWSMAN_REMARKETING_ID``,
        ``NEWSMAN_WEBHOOK_SECRET``, ``NEWSMAN_API_ENDPOINT``. A variable that is not set, or
        is empty, is left out.

        :param environ: Where to read from; default ``os.environ``
        :param options: As for the constructor; they win over the environment
        """
        source = os.environ if environ is None else environ
        found = {name: source.get(variable, "").strip() for name, variable in _ENV.items()}
        given: dict[str, Any] = {name: value for name, value in found.items() if value != ""}
        given.update(options)

        return cls(**given)

    def __repr__(self) -> str:
        return f"NewsmanPlugin(list_id={self.list_id!r})"

    def on_app_init(self, app_config: AppConfig) -> AppConfig:
        """Called by Litestar when the application is made."""
        # A dependency the application named the same itself is left alone.
        app_config.dependencies.setdefault(self._client_key, Provide(self.client))
        app_config.dependencies.setdefault(self._mailer_key, Provide(self.mailer))
        for name, value in (
            ("AsyncNewsman", AsyncNewsman),
            ("AsyncTransactionalMailer", AsyncTransactionalMailer),
            ("NewsmanClient", NewsmanClient),
            ("NewsmanMailer", NewsmanMailer),
        ):
            app_config.signature_namespace.setdefault(name, value)
        app_config.on_shutdown.append(self.aclose)
        if self._on_webhook is not None:
            app_config.route_handlers.append(self._webhook_handler(self._on_webhook))

        return app_config

    async def client(self) -> AsyncNewsman:
        """The async client of the application: one, shared, made at its first use.

        Handlers get it as the dependency ``newsman``; elsewhere ``await plugin.client()``.

        :raises RuntimeError: When the plugin was given no token
        """
        if self._client is None:
            if not self._configured:
                raise RuntimeError(
                    "NewsMAN is not configured: give NewsmanPlugin a token (or a user_id and "
                    "an api_key), or set NEWSMAN_API_TOKEN for NewsmanPlugin.from_env()."
                )
            self._client = AsyncNewsman(**self._options)

        return self._client

    async def mailer(self) -> AsyncTransactionalMailer:
        """Sends transactional email through the list of the plugin.

        Handlers get it as the dependency ``newsman_mailer``.

        :raises RuntimeError: When the plugin has no ``list_id``
        """
        if self.list_id is None or self.list_id == "":
            raise RuntimeError(
                "Sending email through NewsMAN needs a list: give NewsmanPlugin a list_id "
                "(NEWSMAN_LIST_ID)."
            )

        return AsyncTransactionalMailer(
            await self.client(), list_id=self.list_id, account_id=self.account_id or None
        )

    async def send_email(self, email: Any) -> list[SendResult]:
        """Sends one transactional email, given as a dict (see ``newsman.email``).

        Made to be handed to a background task, so the answer of the page does not wait for
        NewsMAN::

            @post("/orders")
            async def place(data: Order) -> Response[Order]:
                email = {"from": ..., "to": ..., "subject": ..., "html": ...}
                return Response(data, background=BackgroundTask(plugin.send_email, email))
        """
        mailer = await self.mailer()

        return await mailer.send(email)

    def tracking_script(self, nonce: str | None = None) -> TrackingScript:
        """A tracking script for the remarketing id of the plugin.

            html = plugin.tracking_script().view_product({...}).render()

        :param nonce: The nonce of the page's Content Security Policy, when it has one
        :raises RuntimeError: When the plugin has no ``remarketing_id``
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

    async def aclose(self) -> None:
        """Closes the connections of the client. Litestar calls it when the application stops."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _webhook_handler(self, handler: WebhookHandler) -> Any:
        plugin = self

        # NewsMAN does not sign its calls: the secret in the URL is what proves where they
        # come from. Kept out of the generated API description for the same reason.
        @post(
            self._webhook_path,
            name="newsman_webhook",
            status_code=200,
            include_in_schema=False,
            signature_namespace={"Request": Request, "Response": Response, "Any": Any},
        )
        async def newsman_webhook(request: Request[Any, Any, Any]) -> Response[dict[str, Any]]:
            secret = request.path_params.get("secret")
            if not is_webhook_secret_valid(plugin._webhook_secret or "", secret):
                return Response({"error": "Not found"}, status_code=404)
            try:
                events = await webhook_events_from_asgi(
                    request.scope, request.receive, max_bytes=plugin._webhook_max_bytes
                )
            except InvalidArgumentError:
                return Response({"error": "The events cannot be read"}, status_code=400)
            for event in events:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result

            return Response({"received": len(events)})

        return newsman_webhook
