"""NewsMAN for Apache Airflow: a connection type, a hook, operators and a sensor.

    from newsman_bridge_airflow import (
        NewsmanImportSensor,
        NewsmanImportSubscribersOperator,
        NewsmanSyncOrdersOperator,
    )

    import_customers = NewsmanImportSubscribersOperator(
        task_id="import_customers", list_id=1000, subscribers=rows
    )
    wait = NewsmanImportSensor(task_id="wait", import_ids=import_customers.output)
    sync_orders = NewsmanSyncOrdersOperator(task_id="sync_orders", list_id=1000, orders=orders)

The account is an Airflow connection of the type ``newsman``; a task never holds the token.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from ._version import __version__

if TYPE_CHECKING:
    from .hooks import NewsmanHook
    from .operators import (
        NewsmanCallOperator,
        NewsmanImportSubscribersOperator,
        NewsmanSyncOrdersOperator,
    )
    from .sensors import NewsmanImportSensor

__all__ = [
    "NewsmanCallOperator",
    "NewsmanHook",
    "NewsmanImportSensor",
    "NewsmanImportSubscribersOperator",
    "NewsmanSyncOrdersOperator",
    "__version__",
]

# Airflow imports this package whenever it lists its providers, so the classes (and with them
# the NewsMAN SDK) are loaded only when one of them is asked for.
_MODULES = {
    "NewsmanHook": ".hooks",
    "NewsmanCallOperator": ".operators",
    "NewsmanImportSubscribersOperator": ".operators",
    "NewsmanSyncOrdersOperator": ".operators",
    "NewsmanImportSensor": ".sensors",
}


def __getattr__(name: str) -> Any:
    module = _MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    return getattr(import_module(module, __name__), name)
