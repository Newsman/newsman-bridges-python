"""The NewsMAN operators: import subscribers, sync orders, call any API operation.

    from newsman_bridge_airflow import NewsmanImportSubscribersOperator

    NewsmanImportSubscribersOperator(
        task_id="import_customers",
        list_id=1000,
        subscribers=[{"email": "ana@example.com", "firstname": "Ana"}],
        segments=["tag_customers"],
    )

The account comes from an Airflow connection (see :class:`~newsman_bridge_airflow.NewsmanHook`);
a task never holds the token.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from ._compat import AirflowFailException, BaseOperator, Context
from .hooks import NewsmanHook

__all__ = [
    "NewsmanCallOperator",
    "NewsmanImportSubscribersOperator",
    "NewsmanSyncOrdersOperator",
]


class NewsmanImportSubscribersOperator(BaseOperator):
    """Imports subscribers into a NewsMAN list.

    NewsMAN imports in the background: the task ends as soon as the subscribers are handed
    over, and returns the ids of the imports. Put a
    :class:`~newsman_bridge_airflow.NewsmanImportSensor` after it to wait for them.

    :param subscribers: One dict per subscriber: "email" and what else is known ("firstname",
        "lastname", ...); any other key is saved as a property of the subscriber. A list, the
        output of another task, or a JSON text. (templated)
    :param list_id: The list to import into. Default: the list of the connection. (templated)
    :param segments: Segment ids to add the subscribers to; a tag is "tag_<name>". (templated)
    :param delay_seconds: Start the imports after this many seconds. Default 0: now.
    :param newsman_conn_id: The Airflow connection of the NewsMAN account
    :returns: The import ids, a list of texts (the XCom value of the task)
    """

    template_fields: Sequence[str] = ("list_id", "subscribers", "segments")
    template_fields_renderers = {"subscribers": "json", "segments": "json"}  # noqa: RUF012
    ui_color = "#e8f0fe"

    def __init__(
        self,
        *,
        subscribers: Any,
        list_id: int | str | None = None,
        segments: Any = None,
        delay_seconds: int = 0,
        newsman_conn_id: str = NewsmanHook.default_conn_name,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.subscribers = subscribers
        self.list_id = list_id
        self.segments = segments
        self.delay_seconds = delay_seconds
        self.newsman_conn_id = newsman_conn_id

    def execute(self, context: Context) -> list[str]:
        rows = _Counted(_items(self.subscribers, "subscribers"))
        segments = None if self.segments is None else list(_items(self.segments, "segments"))

        import_ids = NewsmanHook(self.newsman_conn_id).import_subscribers(
            rows, list_id=self.list_id, segments=segments, delay_seconds=self.delay_seconds
        )
        self.log.info(
            "Handed %d subscriber(s) to NewsMAN in %d import(s): %s",
            rows.count,
            len(import_ids),
            ", ".join(import_ids) or "none",
        )

        return import_ids


class NewsmanSyncOrdersOperator(BaseOperator):
    """Saves orders in NewsMAN remarketing.

    For the first load of the order history of a shop, or a nightly catch-up.

    :param orders: One dict per order, as ``newsman.orders.create_order`` gives it. A list,
        the output of another task, or a JSON text. (templated)
    :param list_id: The list linked to the shop. Default: the list of the connection.
        (templated)
    :param newsman_conn_id: The Airflow connection of the NewsMAN account
    :param fail_on_refused: Fail the task when NewsMAN did not save an order. Default False:
        a refused order is a warning in the log, because NewsMAN refuses it again on a retry
        (bad data does not get better by waiting). True to be alerted: the task fails, after
        every order was sent, and is not tried again.
    :returns: Order number => ``{"saved": ..., "errors": [...]}``, as NewsMAN answered (the
        XCom value of the task). An order NewsMAN did not save is also written to the log as
        a warning.
    :raises AirflowFailException: With ``fail_on_refused``, when NewsMAN did not save an order
    """

    template_fields: Sequence[str] = ("list_id", "orders")
    template_fields_renderers = {"orders": "json"}  # noqa: RUF012
    ui_color = "#e8f0fe"

    def __init__(
        self,
        *,
        orders: Any,
        list_id: int | str | None = None,
        newsman_conn_id: str = NewsmanHook.default_conn_name,
        fail_on_refused: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.orders = orders
        self.list_id = list_id
        self.newsman_conn_id = newsman_conn_id
        self.fail_on_refused = fail_on_refused

    def execute(self, context: Context) -> dict[str, dict[str, Any]]:
        orders = _Counted(_items(self.orders, "orders"))

        results = NewsmanHook(self.newsman_conn_id).sync_orders(orders, list_id=self.list_id)
        refused = {
            order_no: result for order_no, result in results.items() if not result.get("saved")
        }
        for order_no, result in refused.items():
            self.log.warning(
                "NewsMAN did not save order %s: %s",
                order_no,
                "; ".join(str(reason) for reason in result.get("errors") or [])
                or "no reason given",
            )
        self.log.info(
            "Sent %d order(s) to NewsMAN: %d saved, %d not saved.",
            orders.count,
            len(results) - len(refused),
            len(refused),
        )
        if refused and self.fail_on_refused:
            raise AirflowFailException(
                f"NewsMAN did not save {len(refused)} order(s): " + ", ".join(refused)
            )

        return results


class NewsmanCallOperator(BaseOperator):
    """Calls one operation of the NewsMAN API and returns its result.

        NewsmanCallOperator(
            task_id="count_subscribers",
            operation="list.count",
            parameters={"list_id": 1000},
        )

    :param operation: The operation id, "namespace.method", with the names of the API, for
        example "subscriber.getByEmail". (templated)
    :param parameters: Parameter name => value, with the names of the API. A dict, the output
        of another task, or a JSON text. (templated) It is not called ``params`` because every
        Airflow task already has ``params``, with another meaning.
    :param newsman_conn_id: The Airflow connection of the NewsMAN account
    :returns: What NewsMAN answered (the XCom value of the task). Set ``do_xcom_push=False``
        when the answer is large or not needed.
    """

    template_fields: Sequence[str] = ("operation", "parameters")
    template_fields_renderers = {"parameters": "json"}  # noqa: RUF012
    ui_color = "#e8f0fe"

    def __init__(
        self,
        *,
        operation: str,
        parameters: Any = None,
        newsman_conn_id: str = NewsmanHook.default_conn_name,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.operation = operation
        self.parameters = parameters
        self.newsman_conn_id = newsman_conn_id

    def execute(self, context: Context) -> Any:
        parameters = _decoded(self.parameters, "parameters")
        if parameters is not None and not isinstance(parameters, Mapping):
            raise AirflowFailException(
                "The parameters must be a dict of parameter name => value, for example "
                '{"list_id": 1000}.'
            )

        return NewsmanHook(self.newsman_conn_id).call(self.operation, parameters)


class _Counted:
    """Passes items on one at a time and counts them, so a generator is never read twice."""

    def __init__(self, items: Iterable[Any]) -> None:
        self._items = items
        self.count = 0

    def __iter__(self) -> Iterator[Any]:
        for item in self._items:
            self.count += 1
            yield item


def _decoded(value: Any, name: str) -> Any:
    """A templated value as data: a JSON text is decoded, anything else is taken as it is."""
    if not isinstance(value, (str, bytes)):
        return value
    try:
        return json.loads(value)
    except ValueError:
        raise AirflowFailException(
            f"The {name} are a text that is not JSON. Give a list or a dict, the output of "
            "another task, or a template that gives JSON, for example "
            "\"{{ ti.xcom_pull(task_ids='rows') | tojson }}\"."
        ) from None


def _items(value: Any, name: str) -> Iterable[Any]:
    """A templated value that must be a list of things, ready to be read one at a time."""
    decoded = _decoded(value, name)
    if isinstance(decoded, (str, bytes, Mapping)) or not isinstance(decoded, Iterable):
        raise AirflowFailException(f"The {name} must be a list, one item for each of the {name}.")

    return decoded
