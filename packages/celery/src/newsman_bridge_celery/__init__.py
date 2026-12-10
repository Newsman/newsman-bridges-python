"""NewsMAN for Celery: send data to NewsMAN from the task queue.

    from celery import Celery
    from newsman_bridge_celery import NewsmanTasks

    app = Celery("shop", broker="redis://localhost:6379/0")
    newsman = NewsmanTasks(app, token=os.environ["NEWSMAN_API_TOKEN"])

    newsman.import_subscribers.delay(1000, rows, segments=["tag_customers"])
    newsman.sync_orders.delay(1000, orders)

The token stays in the worker: it is never part of a task message.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from celery import Celery, Task
from newsman import ImportInterruptedError, Newsman, RateLimitError
from newsman.importer import SubscriberImporter
from newsman.orders import OrderSync

from ._version import __version__
from .ratelimit import RedisRateLimiter

__all__ = ["NewsmanTasks", "RedisRateLimiter", "__version__"]


class NewsmanTasks:
    """Registers the NewsMAN tasks on a Celery application.

    Make it in the module the workers import (where the Celery application is made), so the
    workers know the tasks.

    :param app: The Celery application
    :param token: The API key, "<user id>-<API key>"; or give ``client``
    :param client: A function that returns the ``newsman.Newsman`` client to use, for a
        project that already has one (Django: ``newsman_bridge_django.get_client``)
    :param rate_limit_delay: Seconds a task waits before it is tried again after NewsMAN said
        the rate limit was reached. Default 65: NewsMAN refuses the account for 60 seconds.
    :param max_retries: How many times a task is tried again after a rate limit. Default 5.
    :param name_prefix: Put before the task names: "newsman" gives "newsman.import_subscribers"
        and "newsman.sync_orders". Change it when one application serves several accounts.
    :param client_options: Any other option of ``newsman.Newsman`` (``timeout``,
        ``rate_limiter``, ``endpoint``, ...), used with ``token``
    """

    def __init__(
        self,
        app: Celery,
        *,
        token: str | None = None,
        client: Callable[[], Newsman] | None = None,
        rate_limit_delay: float = 65.0,
        max_retries: int = 5,
        name_prefix: str = "newsman",
        **client_options: Any,
    ) -> None:
        if client is not None and (token is not None or client_options):
            raise ValueError(
                "Give NewsmanTasks a token (with client options) or a client, not both."
            )
        self._factory = client
        self._options: dict[str, Any] = {
            "user_agent_suffix": f"newsman-bridge-celery/{__version__}",
            **client_options,
        }
        if token is not None:
            self._options["token"] = token
        self._configured = client is not None or token is not None or "user_id" in client_options
        self._rate_limit_delay = rate_limit_delay
        self._lock = threading.Lock()
        self._client: Newsman | None = None
        self._pid = 0

        bridge = self

        @app.task(bind=True, name=f"{name_prefix}.import_subscribers", max_retries=max_retries)
        def import_subscribers(
            self: Task[Any, Any],
            list_id: int | str,
            subscribers: list[dict[str, Any]],
            segments: list[int | str] | None = None,
        ) -> dict[str, Any]:
            try:
                import_ids = SubscriberImporter(bridge.client()).import_(
                    list_id, subscribers, segments=segments
                )
            except ImportInterruptedError:
                # A part is already with NewsMAN: trying again would send it twice.
                raise
            except RateLimitError as error:
                raise self.retry(exc=error, countdown=bridge._rate_limit_delay) from error

            return {"list_id": list_id, "import_ids": import_ids, "count": len(subscribers)}

        @app.task(bind=True, name=f"{name_prefix}.sync_orders", max_retries=max_retries)
        def sync_orders(
            self: Task[Any, Any], list_id: int | str, orders: list[dict[str, Any]]
        ) -> dict[str, Any]:
            try:
                return dict(OrderSync(bridge.client()).save_orders(list_id, orders))
            except RateLimitError as error:
                raise self.retry(exc=error, countdown=bridge._rate_limit_delay) from error

        #: Imports subscribers into a list: ``import_subscribers.delay(list_id, rows,
        #: segments=None)``. One dict per subscriber ("email" and what else is known; any other
        #: key is saved as a property). Send one task per chunk of a few thousand rows: the
        #: message stays small, and a task that fails sends again only its own rows. Returns
        #: ``{"list_id", "import_ids", "count"}``: NewsMAN imports in the background, follow an
        #: import with the ``import.status`` operation.
        self.import_subscribers = import_subscribers
        #: Saves orders in NewsMAN remarketing: ``sync_orders.delay(list_id, orders)``. One
        #: dict per order, as ``newsman.orders.create_order`` gives it. For the first load of
        #: the order history or a nightly catch-up. Returns what NewsMAN answered for each
        #: order number.
        self.sync_orders = sync_orders

    def client(self) -> Newsman:
        """The client of this worker process: made at its first use, one per process."""
        with self._lock:
            # A worker that was forked must not share the connections of its parent.
            if self._client is None or self._pid != os.getpid():
                if not self._configured:
                    raise RuntimeError(
                        "NewsMAN is not configured: give NewsmanTasks a token or a client."
                    )
                self._client = (
                    self._factory() if self._factory is not None else Newsman(**self._options)
                )
                self._pid = os.getpid()

            return self._client
