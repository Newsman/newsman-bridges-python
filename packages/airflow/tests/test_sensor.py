from __future__ import annotations

from typing import Any

import pytest
from airflow.sdk import PokeReturnValue
from newsman.testing import MockApi

from newsman_bridge_airflow import NewsmanImportSensor
from newsman_bridge_airflow._compat import AirflowFailException

CONTEXT: Any = {}
FINISHED = {"status": "finished", "total_rows": 2, "data": {"new": 2, "updated": 0}}


def poke(sensor: NewsmanImportSensor) -> PokeReturnValue:
    return sensor.poke(CONTEXT)


def test_the_sensor_is_done_when_every_import_finished(api: MockApi) -> None:
    api.reply(FINISHED).reply(FINISHED)

    result = poke(NewsmanImportSensor(task_id="wait", import_ids=["imp-1", "imp-2"]))

    assert result.is_done
    assert result.xcom_value == {"imp-1": FINISHED, "imp-2": FINISHED}
    assert [request.operation for request in api.requests] == ["import.status", "import.status"]
    assert [request.params["import_id"] for request in api.requests] == ["imp-1", "imp-2"]


@pytest.mark.parametrize("state", ["new", "running"])
def test_the_sensor_waits_while_an_import_is_not_finished(api: MockApi, state: str) -> None:
    api.reply(FINISHED).reply({"status": state})

    result = poke(NewsmanImportSensor(task_id="wait", import_ids=["imp-1", "imp-2"]))

    assert not result.is_done
    assert result.xcom_value is None


def test_an_import_that_ended_in_an_error_fails_the_task_without_another_try(api: MockApi) -> None:
    api.reply(FINISHED).reply({"status": "error"})
    sensor = NewsmanImportSensor(task_id="wait", import_ids=["imp-1", "imp-2"])

    with pytest.raises(AirflowFailException, match=r"1 of 2 import\(s\) ended in an error: imp-2"):
        poke(sensor)


def test_a_rate_limit_makes_the_sensor_ask_again_at_the_next_poke(api: MockApi) -> None:
    api.reply_error(15, "Rate limit exceeded").reply(FINISHED)
    sensor = NewsmanImportSensor(task_id="wait", import_ids=["imp-1"])

    assert not poke(sensor).is_done
    assert poke(sensor).is_done


def test_a_refused_token_fails_the_sensor_without_another_try(api: MockApi) -> None:
    api.reply_error(403, "Invalid API Key")

    with pytest.raises(AirflowFailException, match="Invalid API Key"):
        poke(NewsmanImportSensor(task_id="wait", import_ids=["imp-1"]))


@pytest.mark.parametrize("import_ids", ["imp-1", ' ["imp-1"]', ("imp-1", "imp-1")])
def test_the_import_ids_can_be_one_id_a_json_text_or_a_list(api: MockApi, import_ids: Any) -> None:
    api.reply(FINISHED)

    result = poke(NewsmanImportSensor(task_id="wait", import_ids=import_ids))

    assert result.xcom_value == {"imp-1": FINISHED}
    assert len(api.requests) == 1


def test_the_import_ids_are_a_template(api: MockApi) -> None:
    api.reply(FINISHED)
    sensor = NewsmanImportSensor(task_id="wait", import_ids="{{ ids | tojson }}")

    context: Any = {"ids": ["imp-9"]}
    sensor.render_template_fields(context)
    poke(sensor)

    assert api.last_request is not None
    assert api.last_request.params["import_id"] == "imp-9"


@pytest.mark.parametrize("import_ids", [[], None, ""])
def test_nothing_to_wait_for_is_done_at_once(api: MockApi, import_ids: Any) -> None:
    result = poke(NewsmanImportSensor(task_id="wait", import_ids=import_ids))

    assert result.is_done
    assert api.requests == []


def test_in_poke_mode_the_task_asks_until_the_imports_are_finished(api: MockApi) -> None:
    api.reply({"status": "new"}).reply({"status": "running"}).reply(FINISHED)
    sensor = NewsmanImportSensor(task_id="wait", import_ids=["imp-1"], poke_interval=0, timeout=60)

    statuses = sensor.execute(CONTEXT)

    assert statuses == {"imp-1": FINISHED}
    assert len(api.requests) == 3


class _TaskInstance:
    """The little a sensor in reschedule mode asks of the running task."""

    def get_first_reschedule_date(self, context: Any) -> None:
        return None


def test_in_reschedule_mode_the_task_gives_the_worker_back_between_two_pokes(api: MockApi) -> None:
    from airflow.exceptions import AirflowRescheduleException

    api.reply({"status": "running"}).reply(FINISHED)
    context: Any = {"ti": _TaskInstance()}

    def sensor() -> NewsmanImportSensor:
        # Airflow makes the task anew for every poke of a rescheduled sensor.
        return NewsmanImportSensor(
            task_id="wait", import_ids=["imp-1"], mode="reschedule", poke_interval=30, timeout=600
        )

    with pytest.raises(AirflowRescheduleException):
        sensor().execute(context)

    assert sensor().execute(context) == {"imp-1": FINISHED}


def test_the_token_is_not_in_the_log_or_the_result_of_the_sensor(
    api: MockApi, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level("DEBUG")
    api.reply({"status": "running"}).reply(FINISHED)
    sensor = NewsmanImportSensor(task_id="wait", import_ids=["imp-1"])

    results = [poke(sensor).xcom_value, poke(sensor).xcom_value, vars(sensor)]

    output = capsys.readouterr()
    logged = caplog.text + output.out + output.err
    assert "1 of 1 import(s) not finished yet: imp-1" in logged
    assert "s3cr3tk3y" not in logged
    assert "s3cr3tk3y" not in repr(results)
