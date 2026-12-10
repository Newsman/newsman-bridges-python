"""The Airflow names this package uses, taken from where the installed Airflow has them.

Airflow 3.2 moved its exceptions to ``airflow.sdk.exceptions``; Airflow 3.1 has them in
``airflow.exceptions`` only.
"""

from __future__ import annotations

from airflow.sdk import BaseHook, BaseOperator, BaseSensorOperator, Context, PokeReturnValue

try:
    from airflow.sdk.exceptions import AirflowFailException
except ImportError:  # Airflow 3.1
    from airflow.exceptions import AirflowFailException  # type: ignore[no-redef]

__all__ = [
    "AirflowFailException",
    "BaseHook",
    "BaseOperator",
    "BaseSensorOperator",
    "Context",
    "PokeReturnValue",
]
