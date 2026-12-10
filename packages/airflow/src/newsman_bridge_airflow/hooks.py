"""The NewsMAN hook: an Airflow connection turned into a NewsMAN client.

from newsman_bridge_airflow import NewsmanHook

hook = NewsmanHook()                       # the connection "newsman_default"
lists = hook.call("list.all")
newsman = hook.get_conn()                  # the newsman.Newsman client itself
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from newsman import (
    AccessDeniedError,
    AuthenticationError,
    ImportInterruptedError,
    InvalidArgumentError,
    MissingParameterError,
    Newsman,
    RateLimitError,
    UnknownOperationError,
)
from newsman.importer import SubscriberImporter
from newsman.orders import OrderSync

from ._compat import AirflowFailException, BaseHook
from ._version import __version__
from .get_provider_info import (
    CONNECTION_TYPE,
    EXTRA_FIELDS,
    HIDDEN_FIELDS,
    HOOK_NAME,
    PLACEHOLDERS,
    RELABELING,
)

__all__ = ["NewsmanHook"]

#: The errors no later try can repair: the task fails at once, whatever its ``retries``.
_NO_RETRY = (
    AuthenticationError,
    AccessDeniedError,
    InvalidArgumentError,
    MissingParameterError,
    UnknownOperationError,
)


class NewsmanHook(BaseHook):
    """Talks to NewsMAN with the account of an Airflow connection.

    The connection has the type ``newsman``:

    - Password: the token of the account, "<user id>-<API key>". Or put the user id in Login
      and only the API key in Password.
    - Extra (all optional): ``list_id`` (the list a task works on when it names none),
      ``endpoint`` (another API address), ``timeout`` (seconds one call may take).

    The token is read from the connection when the first call is made and is never written to
    a log.

    :param newsman_conn_id: The id of the connection. Default "newsman_default".
    :param client_options: Any other option of ``newsman.Newsman``, for example
        ``{"rate_limiter": ...}`` or ``{"wait_on_rate_limit": True}``
    """

    conn_name_attr = "newsman_conn_id"
    default_conn_name = "newsman_default"
    conn_type = CONNECTION_TYPE
    hook_name = HOOK_NAME

    def __init__(
        self,
        newsman_conn_id: str = default_conn_name,
        *,
        client_options: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.newsman_conn_id = newsman_conn_id
        self._client_options = dict(client_options or {})
        self._client: Newsman | None = None
        self._list_id: int | str | None = None

    def get_conn(self) -> Newsman:
        """The NewsMAN client of the connection. It is made once and kept.

        :raises AirflowFailException: When the connection cannot be used (no token, a token in
            the wrong form, a bad endpoint or timeout)
        """
        if self._client is None:
            connection = self.get_connection(self.newsman_conn_id)
            extra = connection.extra_dejson
            settings: dict[str, Any] = {
                "user_agent_suffix": f"newsman-bridge-airflow/{__version__}"
            }
            login = (connection.login or "").strip()
            if login != "":
                settings["user_id"] = login
                settings["api_key"] = connection.password or None
            else:
                settings["token"] = connection.password or None
            if not _is_empty(extra.get("endpoint")):
                settings["endpoint"] = extra["endpoint"]
            if not _is_empty(extra.get("timeout")):
                settings["timeout"] = _number(extra["timeout"])
            settings.update(self._client_options)
            try:
                self._client = Newsman(**settings)
            except InvalidArgumentError as error:
                raise AirflowFailException(
                    f"The Airflow connection {self.newsman_conn_id!r} cannot be used: {error}"
                ) from error
            self._list_id = _list_id(extra.get("list_id"))

        return self._client

    @property
    def list_id(self) -> int | str | None:
        """The default list of the connection (its extra ``list_id``), or None."""
        self.get_conn()

        return self._list_id

    def call(self, operation: str, params: Mapping[str, Any] | None = None) -> Any:
        """Calls one API operation and returns its result.

            count = hook.call("list.count", {"list_id": 1000})

        :param operation: The operation id, "namespace.method", with the names of the API
        :param params: Parameter name => value, with the names of the API
        """
        with self._errors():
            return self.get_conn().call(operation, params)

    def import_subscribers(
        self,
        subscribers: Iterable[Mapping[str, Any]],
        *,
        list_id: int | str | None = None,
        segments: Iterable[int | str] | None = None,
        delay_seconds: int = 0,
    ) -> list[str]:
        """Hands subscribers to NewsMAN, which imports them in the background.

            import_ids = hook.import_subscribers(
                [{"email": "ana@example.com", "firstname": "Ana"}], segments=["tag_customers"]
            )

        :param subscribers: One dict per subscriber: "email" and what else is known; a key
            that is not a standard field is saved as a property. A list, a generator or a
            database cursor.
        :param list_id: The list to import into. Default: the list of the connection.
        :param segments: Segment ids to add the subscribers to; a tag is "tag_<name>"
        :param delay_seconds: Start the imports after this many seconds; 0 for now
        :returns: The ids of the imports NewsMAN queued
        """
        with self._errors():
            return SubscriberImporter(self.get_conn()).import_(
                self._list(list_id), subscribers, segments=segments, delay_seconds=delay_seconds
            )

    def import_statuses(self, import_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Asks NewsMAN once for the state of each import.

        :param import_ids: The ids ``import_subscribers()`` returned
        :returns: Import id => what NewsMAN answered; its "status" is "new", "running",
            "finished" or "error"
        """
        with self._errors():
            statuses = SubscriberImporter(self.get_conn()).wait_until_done(import_ids, timeout=0)

        return {import_id: dict(status) for import_id, status in statuses.items()}

    def sync_orders(
        self, orders: Iterable[Any], *, list_id: int | str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Saves orders in NewsMAN remarketing.

            results = hook.sync_orders([create_order(order_no="100042", ...)])

        :param orders: One dict per order, as ``newsman.orders.create_order`` gives it. A
            list, a generator or a database cursor.
        :param list_id: The list linked to the shop. Default: the list of the connection.
        :returns: Order number => ``{"saved": ..., "errors": [...]}``, as NewsMAN answered
        """
        with self._errors():
            results = OrderSync(self.get_conn()).save_orders(self._list(list_id), orders)

        return {order_no: dict(result) for order_no, result in results.items()}

    def test_connection(self) -> tuple[bool, str]:
        """Checks the connection by reading the lists of the account."""
        try:
            answer = self.get_conn().list.all()
            lists = answer if isinstance(answer, list) else []
            default = self._list_id
            if default is not None and not any(
                isinstance(row, Mapping) and str(row.get("list_id")) == str(default)
                for row in lists
            ):
                return (
                    False,
                    f"NewsMAN answered, but the account has no list with the id {default}.",
                )
        except Exception as error:  # noqa: BLE001 - the connection test reports, it never raises
            return False, str(error)

        return True, f"Connected to NewsMAN. The account has {len(lists)} list(s)."

    @classmethod
    def get_ui_field_behaviour(cls) -> dict[str, Any]:
        """How the connection form shows the standard fields, for Airflow 3.1.

        Airflow 3.2 and later read this from the provider information.
        """
        return {
            "hidden_fields": list(HIDDEN_FIELDS),
            "relabeling": dict(RELABELING),
            "placeholders": dict(PLACEHOLDERS),
        }

    @classmethod
    def get_connection_form_widgets(cls) -> dict[str, Any]:
        """The extra fields of the connection form, for Airflow 3.1.

        Airflow 3.2 and later read them from the provider information.
        """
        from flask_appbuilder.fieldwidgets import BS3TextFieldWidget
        from flask_babel import lazy_gettext
        from wtforms import IntegerField, StringField
        from wtforms.validators import Optional

        kinds = {"integer": IntegerField, "string": StringField}

        return {
            name: kinds[kind](
                lazy_gettext(label),
                validators=[Optional()],
                description=description,
                widget=BS3TextFieldWidget(),
            )
            for name, (label, kind, description) in EXTRA_FIELDS.items()
        }

    def _list(self, list_id: int | str | None) -> int | str:
        """The list a call works on: the one given, or the one of the connection."""
        chosen = _list_id(list_id)
        if chosen is None:
            chosen = self.list_id
        if chosen is None:
            raise AirflowFailException(
                "No NewsMAN list was named: give list_id, or set the default list ID of the "
                f"Airflow connection {self.newsman_conn_id!r}."
            )

        return chosen

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """Decides what Airflow does with the task when the SDK raises.

        A rate limit is raised as it is, so Airflow tries the task again when it has retries
        left. An error no later try can repair becomes an ``AirflowFailException``: the task
        fails at once. Any other error is raised as it is.
        """
        try:
            yield
        except RateLimitError as error:
            self.log.warning(
                "NewsMAN refused %s: the rate limit was reached. NewsMAN takes calls again "
                "after about a minute.",
                error.operation,
            )
            raise
        except ImportInterruptedError as error:
            # A part is already with NewsMAN: trying again would send it twice.
            raise AirflowFailException(
                f"{error} Imports already queued: {', '.join(error.import_ids) or 'none'}. "
                "The task is not tried again, because that would send the first part twice."
            ) from error
        except _NO_RETRY as error:
            raise AirflowFailException(str(error)) from error


def _is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _number(value: object) -> object:
    """A number written as text (a connection made from a URI) as a number."""
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return value  # The client says what is wrong with it.

    return value


def _list_id(value: object) -> int | str | None:
    """A list id as the API takes it: a whole number where it is one, None for none."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text == "":
        return None

    return int(text) if text.isascii() and text.isdigit() else text
