from __future__ import annotations

import functools
import json
import os
import tempfile
from collections.abc import Callable
from typing import Any

import pytest

# Airflow writes its settings and logs under AIRFLOW_HOME as soon as it is imported: the tests
# give it a folder of their own, removed when the tests end. No Airflow has to run.
_AIRFLOW_HOME = tempfile.TemporaryDirectory(prefix="newsman-bridge-airflow-tests-")
os.environ["AIRFLOW_HOME"] = _AIRFLOW_HOME.name
os.environ["AIRFLOW__CORE__LOAD_EXAMPLES"] = "False"
# Lets a test call execute() of a task itself; Airflow refuses or warns without it.
os.environ["AIRFLOW__CORE__UNIT_TEST_MODE"] = "True"

from newsman import Newsman  # noqa: E402
from newsman.testing import MockApi  # noqa: E402

from newsman_bridge_airflow import hooks  # noqa: E402

#: The token of the test connection. Its key must never show up in a log or a result.
TOKEN = "77-s3cr3tk3y"
SECRET = "s3cr3tk3y"


def _no_sleep(seconds: float) -> None:
    return None


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> MockApi:
    """A fake NewsMAN API that every client made by the hook talks to."""
    api = MockApi()
    monkeypatch.setattr(
        hooks, "Newsman", functools.partial(Newsman, transport=api, _sleep=_no_sleep)
    )

    return api


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Defines an Airflow connection the way Airflow reads one from the environment."""

    def define(conn_id: str = "newsman_default", **fields: Any) -> None:
        settings = {"conn_type": "newsman", "password": TOKEN, **fields}
        monkeypatch.setenv(f"AIRFLOW_CONN_{conn_id.upper()}", json.dumps(settings))

    return define


@pytest.fixture(autouse=True)
def default_connection(connection: Callable[..., None]) -> None:
    """The connection "newsman_default", with the token and list 1000 as the default list."""
    connection(extra={"list_id": 1000})
