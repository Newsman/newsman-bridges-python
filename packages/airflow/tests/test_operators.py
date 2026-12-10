from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from newsman import RateLimitError
from newsman.testing import MockApi

from newsman_bridge_airflow import (
    NewsmanCallOperator,
    NewsmanImportSubscribersOperator,
    NewsmanSyncOrdersOperator,
)
from newsman_bridge_airflow._compat import AirflowFailException

ROWS = [
    {"email": "ana@newsman.dev", "firstname": "Ana", "city": "Cluj"},
    {"email": "ion@newsman.dev", "firstname": "Ion"},
]
ORDER = {
    "order_no": "100042",
    "email": "john@newsman.dev",
    "firstname": "John",
    "lastname": "Doe",
    "phone": "",
    "shipping": 0,
    "fees": 0,
    "total": "49.98",
    "currency": "RON",
    "products": [{"id": 23, "quantity": 2, "price": "24.99", "variation_code": ""}],
}
#: What a task sees while it runs; the operators read nothing from it.
CONTEXT: Any = {}


def render(task: Any, **values: Any) -> None:
    """Fills the templates of the task, as Airflow does before it runs the task."""
    task.render_template_fields(values)


def test_import_subscribers_hands_the_rows_over_and_returns_the_import_ids(api: MockApi) -> None:
    api.reply("imp-1")
    task = NewsmanImportSubscribersOperator(
        task_id="import", list_id=2000, subscribers=ROWS, segments=[7, "tag_vip"]
    )

    import_ids = task.execute(CONTEXT)

    assert import_ids == ["imp-1"]
    request = api.last_request
    assert request is not None
    assert request.operation == "import.jsonl"
    assert request.params["list_id"] == 2000
    assert request.params["segments"] == [7, "tag_vip"]
    lines = [json.loads(line) for line in request.params["json_lines"].split("\n")]
    assert lines == ROWS


def test_import_subscribers_uses_the_list_of_the_connection(api: MockApi) -> None:
    api.reply("imp-1")

    NewsmanImportSubscribersOperator(task_id="import", subscribers=ROWS).execute(CONTEXT)

    assert api.last_request is not None
    assert api.last_request.params["list_id"] == 1000


def test_import_subscribers_uses_the_connection_it_is_given(
    api: MockApi, connection: Callable[..., None]
) -> None:
    connection("newsman_shop", login="55", password="otherk3y", extra={"list_id": 3000})
    api.reply("imp-1")

    NewsmanImportSubscribersOperator(
        task_id="import", subscribers=ROWS, newsman_conn_id="newsman_shop"
    ).execute(CONTEXT)

    request = api.last_request
    assert request is not None
    assert request.headers["authorization"] == "Bearer 55-otherk3y"
    assert request.params["list_id"] == 3000


def test_import_subscribers_can_start_the_import_later(api: MockApi) -> None:
    api.reply("imp-1")

    NewsmanImportSubscribersOperator(task_id="import", subscribers=ROWS, delay_seconds=600).execute(
        CONTEXT
    )

    request = api.last_request
    assert request is not None
    assert request.operation == "import.schedulejsonl"
    assert request.params["delay"] == 600


def test_the_fields_of_import_subscribers_are_templates(api: MockApi) -> None:
    api.reply("imp-1")
    task = NewsmanImportSubscribersOperator(
        task_id="import",
        list_id="{{ list }}",
        subscribers=[{"email": "{{ name }}@newsman.dev"}, {"email": "ion@newsman.dev"}],
        segments="{{ segments | tojson }}",
    )

    render(task, list=2000, name="ana", segments=["tag_vip"])
    task.execute(CONTEXT)

    request = api.last_request
    assert request is not None
    assert request.params["list_id"] == 2000
    assert request.params["segments"] == ["tag_vip"]
    assert request.params["json_lines"].split("\n")[0] == '{"email":"ana@newsman.dev"}'


def test_subscribers_can_be_a_json_text_or_a_generator(api: MockApi) -> None:
    api.reply("imp-1").reply("imp-2")

    NewsmanImportSubscribersOperator(task_id="text", subscribers=json.dumps(ROWS)).execute(CONTEXT)
    NewsmanImportSubscribersOperator(
        task_id="generator", subscribers=(row for row in ROWS)
    ).execute(CONTEXT)

    assert [request.params["json_lines"].count("\n") for request in api.requests] == [1, 1]


@pytest.mark.parametrize("subscribers", ["ana@newsman.dev", '"ana@newsman.dev"', None, 7, ROWS[0]])
def test_subscribers_that_are_not_a_list_fail_before_anything_is_sent(
    api: MockApi, subscribers: Any
) -> None:
    task = NewsmanImportSubscribersOperator(task_id="import", subscribers=subscribers)

    with pytest.raises(AirflowFailException, match="subscribers"):
        task.execute(CONTEXT)

    assert api.requests == []


def test_a_subscriber_without_an_email_fails_without_another_try(api: MockApi) -> None:
    task = NewsmanImportSubscribersOperator(task_id="import", subscribers=[{"firstname": "Ana"}])

    with pytest.raises(AirflowFailException, match="Subscriber 1 has no email"):
        task.execute(CONTEXT)


def test_no_subscribers_means_no_call_and_no_import(api: MockApi) -> None:
    assert NewsmanImportSubscribersOperator(task_id="import", subscribers=[]).execute(CONTEXT) == []
    assert api.requests == []


def test_sync_orders_returns_what_newsman_answered(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})

    results = NewsmanSyncOrdersOperator(task_id="orders", list_id=2000, orders=[ORDER]).execute(
        CONTEXT
    )

    assert results == {"100042": {"saved": True, "errors": []}}
    request = api.last_request
    assert request is not None
    assert request.operation == "remarketing.saveOrders"
    assert request.params["list_id"] == 2000
    assert request.params["orders"] == [ORDER]


def test_sync_orders_takes_the_orders_from_a_template(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})
    task = NewsmanSyncOrdersOperator(task_id="orders", orders="{{ orders | tojson }}")

    render(task, orders=[ORDER])
    task.execute(CONTEXT)

    assert api.last_request is not None
    assert api.last_request.params["orders"] == [ORDER]


def test_an_order_newsman_did_not_save_is_a_warning_in_the_log(
    api: MockApi, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(
        {
            "100042": {"saved": True, "errors": []},
            "100043": {"saved": False, "errors": ["Invalid email"]},
        }
    )
    second = {**ORDER, "order_no": "100043", "email": "not an email"}

    results = NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER, second]).execute(CONTEXT)

    assert results["100043"] == {"saved": False, "errors": ["Invalid email"]}
    output = capsys.readouterr()
    logged = caplog.text + output.out + output.err
    assert "NewsMAN did not save order 100043: Invalid email" in logged


def test_with_fail_on_refused_an_order_newsman_did_not_save_fails_the_task(
    api: MockApi,
) -> None:
    api.reply(
        {
            "100042": {"saved": True, "errors": []},
            "100043": {"saved": False, "errors": ["Invalid email"]},
        }
    )
    second = {**ORDER, "order_no": "100043", "email": "not an email"}
    task = NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER, second], fail_on_refused=True)

    with pytest.raises(AirflowFailException, match=r"did not save 1 order\(s\): 100043"):
        task.execute(CONTEXT)

    assert len(api.requests) == 1


def test_with_fail_on_refused_every_order_saved_is_a_success(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})

    task = NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER], fail_on_refused=True)

    assert task.execute(CONTEXT) == {"100042": {"saved": True, "errors": []}}


def test_call_runs_any_operation_and_returns_its_result(api: MockApi) -> None:
    api.reply(252)

    result = NewsmanCallOperator(
        task_id="count", operation="list.count", parameters={"list_id": 1000}
    ).execute(CONTEXT)

    assert result == 252
    request = api.last_request
    assert request is not None
    assert request.operation == "list.count"
    assert request.params == {"list_id": "1000"}


def test_the_fields_of_call_are_templates(api: MockApi) -> None:
    api.reply({"email": "ana@newsman.dev"})
    task = NewsmanCallOperator(
        task_id="call",
        operation="subscriber.{{ method }}",
        parameters='{"list_id": {{ list }}, "email": "{{ email }}"}',
    )

    render(task, method="getByEmail", list=1000, email="ana@newsman.dev")
    task.execute(CONTEXT)

    request = api.last_request
    assert request is not None
    assert request.operation == "subscriber.getByEmail"
    assert request.params == {"list_id": "1000", "email": "ana@newsman.dev"}


def test_call_works_without_parameters(api: MockApi) -> None:
    api.reply([])

    assert NewsmanCallOperator(task_id="lists", operation="list.all").execute(CONTEXT) == []


def test_parameters_that_are_not_a_dict_fail_before_anything_is_sent(api: MockApi) -> None:
    task = NewsmanCallOperator(task_id="call", operation="list.count", parameters=[1000])

    with pytest.raises(AirflowFailException, match="parameters must be a dict"):
        task.execute(CONTEXT)

    assert api.requests == []


def test_every_task_also_keeps_the_params_of_airflow(api: MockApi) -> None:
    task = NewsmanCallOperator(
        task_id="call", operation="list.count", parameters={"list_id": 1}, params={"note": "x"}
    )

    assert task.parameters == {"list_id": 1}
    assert task.params["note"] == "x"


@pytest.mark.parametrize(
    "task",
    [
        NewsmanImportSubscribersOperator(task_id="import", subscribers=ROWS),
        NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER]),
        NewsmanCallOperator(task_id="call", operation="subscriber.saveSubscribe"),
    ],
    ids=["import", "orders", "call"],
)
def test_a_rate_limit_fails_the_task_in_the_way_airflow_tries_again(
    api: MockApi, task: Any
) -> None:
    api.reply_error(15, "Rate limit exceeded")

    with pytest.raises(RateLimitError) as raised:
        task.execute(CONTEXT)

    # Airflow never tries a task again after an AirflowFailException.
    assert not isinstance(raised.value, AirflowFailException)


def test_a_refused_token_fails_the_task_without_another_try(api: MockApi) -> None:
    api.reply_error(403, "Invalid API Key")

    with pytest.raises(AirflowFailException, match="Invalid API Key"):
        NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER]).execute(CONTEXT)


def test_the_token_is_not_in_the_log_the_result_or_the_task(
    api: MockApi, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level("DEBUG")
    api.reply("imp-1").reply({"100042": {"saved": False, "errors": ["Invalid email"]}})
    api.reply({"status": "finished"}).reply_error(403, "Invalid API Key")
    tasks: list[Any] = [
        NewsmanImportSubscribersOperator(task_id="import", subscribers=ROWS),
        NewsmanSyncOrdersOperator(task_id="orders", orders=[ORDER]),
        NewsmanCallOperator(
            task_id="call", operation="import.status", parameters={"import_id": "imp-1"}
        ),
        NewsmanCallOperator(task_id="refused", operation="list.all"),
    ]
    seen: list[Any] = []

    for task in tasks:
        render(task)
        try:
            seen.append(task.execute(CONTEXT))
        except AirflowFailException as error:
            seen.append([str(error), repr(error.__cause__)])
        seen.append({name: getattr(task, name) for name in task.template_fields})
        seen.append(vars(task))

    output = capsys.readouterr()
    logged = caplog.text + output.out + output.err
    assert "Handed 2 subscriber(s) to NewsMAN" in logged
    assert "s3cr3tk3y" not in logged
    assert "s3cr3tk3y" not in repr(seen)
