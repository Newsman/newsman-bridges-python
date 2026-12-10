"""The NewsMAN sensor: waits until imports are finished.

from newsman_bridge_airflow import NewsmanImportSensor

NewsmanImportSensor(
    task_id="wait_for_import",
    import_ids=import_customers.output,
    mode="reschedule",
    poke_interval=60,
    timeout=3600,
)
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from newsman import ImportState, RateLimitError

from ._compat import AirflowFailException, BaseSensorOperator, Context, PokeReturnValue
from .hooks import NewsmanHook
from .operators import _items

__all__ = ["NewsmanImportSensor"]


class NewsmanImportSensor(BaseSensorOperator):
    """Waits until NewsMAN finished the imports.

    Every poke asks NewsMAN for the state of each import. Nothing is kept between two pokes,
    so the sensor works in ``mode="reschedule"`` (the worker is free while it waits) as well
    as in the default ``mode="poke"``.

    The task fails, without another try, when NewsMAN reports that an import ended in an
    error. When NewsMAN answers that the rate limit was reached, the sensor asks again at the
    next poke.

    :param import_ids: The ids to wait for: a list, the output of a
        :class:`~newsman_bridge_airflow.NewsmanImportSubscribersOperator`, one id, or a JSON
        text. (templated)
    :param newsman_conn_id: The Airflow connection of the NewsMAN account
    :returns: Import id => the last state NewsMAN reported, with its counters (the XCom value
        of the task)
    """

    template_fields: Sequence[str] = ("import_ids",)
    template_fields_renderers = {"import_ids": "json"}  # noqa: RUF012
    ui_color = "#e8f0fe"

    def __init__(
        self,
        *,
        import_ids: Any,
        newsman_conn_id: str = NewsmanHook.default_conn_name,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.import_ids = import_ids
        self.newsman_conn_id = newsman_conn_id

    def poke(self, context: Context) -> PokeReturnValue:
        import_ids = _ids(self.import_ids)
        if not import_ids:
            self.log.info("There is no import to wait for.")

            return PokeReturnValue(is_done=True, xcom_value={})

        try:
            statuses = NewsmanHook(self.newsman_conn_id).import_statuses(import_ids)
        except RateLimitError:
            self.log.info("Asking again at the next poke.")

            return PokeReturnValue(is_done=False)

        failed = [
            import_id
            for import_id, status in statuses.items()
            if status.get("status") == ImportState.ERROR
        ]
        if failed:
            raise AirflowFailException(
                f"NewsMAN reports that {len(failed)} of {len(statuses)} import(s) ended in an "
                f"error: {', '.join(failed)}."
            )
        waiting = [
            import_id
            for import_id, status in statuses.items()
            if status.get("status") != ImportState.FINISHED
        ]
        if waiting:
            self.log.info(
                "%d of %d import(s) not finished yet: %s",
                len(waiting),
                len(statuses),
                ", ".join(waiting),
            )

            return PokeReturnValue(is_done=False)

        self.log.info("All %d import(s) finished.", len(statuses))

        return PokeReturnValue(is_done=True, xcom_value=statuses)


def _ids(value: Any) -> list[str]:
    """The import ids as a list of texts, without repeats; one id may be given alone."""
    if isinstance(value, str) and not value.lstrip().startswith("["):
        return [value.strip()] if value.strip() != "" else []
    if value is None:
        return []

    return list(dict.fromkeys(str(import_id) for import_id in _items(value, "import ids")))
