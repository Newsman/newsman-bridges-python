from __future__ import annotations

from typing import Any

import pytest
from celery import Celery
from celery.exceptions import Retry
from newsman import ApiError, ImportInterruptedError, Newsman, RateLimitError
from newsman.testing import MockApi

from newsman_bridge_celery import NewsmanTasks, __version__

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


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def celery_app() -> Celery:
    app = Celery("tests", broker="memory://", backend="cache+memory://")
    # The tasks run in the test process, at once; an error of a task is raised here.
    app.conf.update(task_always_eager=True, task_eager_propagates=True)

    return app


def tasks(api: MockApi, **options: Any) -> NewsmanTasks:
    return NewsmanTasks(celery_app(), token="1-testkey", transport=api, **options)


def test_the_tasks_are_registered_under_their_names(api: MockApi) -> None:
    app = celery_app()
    newsman = NewsmanTasks(app, token="1-testkey", transport=api)

    assert newsman.import_subscribers.name == "newsman.import_subscribers"
    assert newsman.sync_orders.name == "newsman.sync_orders"
    assert {"newsman.import_subscribers", "newsman.sync_orders"} <= set(app.tasks)


def test_a_prefix_gives_a_second_account_its_own_tasks(api: MockApi) -> None:
    app = celery_app()
    NewsmanTasks(app, token="1-testkey", transport=api)
    other = NewsmanTasks(app, token="2-otherkey", transport=api, name_prefix="newsman_b")
    api.reply({"100042": {"saved": True, "errors": []}})

    other.sync_orders.delay(1000, [ORDER])

    assert other.sync_orders.name == "newsman_b.sync_orders"
    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 2-otherkey"


def test_import_subscribers_hands_the_rows_to_newsman(api: MockApi) -> None:
    api.reply("imp-1")

    result = tasks(api).import_subscribers.delay(1000, ROWS, segments=[7, "tag_vip"]).get()

    assert result == {"list_id": 1000, "import_ids": ["imp-1"], "count": 2}
    request = api.last_request
    assert request is not None
    assert request.operation == "import.jsonl"
    assert request.params["list_id"] == 1000
    assert "ana@newsman.dev" in request.params["json_lines"]
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert f"newsman-bridge-celery/{__version__}" in request.headers["user-agent"]


def test_sync_orders_returns_what_newsman_answered(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})

    result = tasks(api).sync_orders.delay(1000, [ORDER]).get()

    assert result == {"100042": {"saved": True, "errors": []}}
    request = api.last_request
    assert request is not None
    assert request.operation == "remarketing.saveOrders"
    assert request.params["orders"][0]["order_no"] == "100042"


def test_the_token_is_not_in_the_task_message(api: MockApi) -> None:
    newsman = tasks(api)

    signature = newsman.sync_orders.s(1000, [ORDER])

    assert "testkey" not in repr(signature)
    assert "testkey" not in repr(dict(signature))


@pytest.mark.parametrize("task", ["import_subscribers", "sync_orders"])
def test_a_rate_limit_puts_the_task_back_for_65_seconds(api: MockApi, task: str) -> None:
    newsman = tasks(api, max_retries=0)
    api.reply_error(15, "Rate limit exceeded")
    asked: list[dict[str, Any]] = []
    target = getattr(newsman, task)

    def retry(*args: Any, **options: Any) -> Retry:
        asked.append(options)

        return Retry()

    target.retry = retry
    with pytest.raises(Retry):
        target.delay(1000, ROWS if task == "import_subscribers" else [ORDER])

    assert len(asked) == 1
    assert asked[0]["countdown"] == 65.0
    assert isinstance(asked[0]["exc"], RateLimitError)


def test_the_delay_after_a_rate_limit_can_be_changed(api: MockApi) -> None:
    newsman = tasks(api, rate_limit_delay=5)
    api.reply_error(15, "Rate limit exceeded")
    asked: list[dict[str, Any]] = []

    def retry(*args: Any, **options: Any) -> Retry:
        asked.append(options)

        return Retry()

    newsman.sync_orders.retry = retry
    with pytest.raises(Retry):
        newsman.sync_orders.delay(1000, [ORDER])

    assert asked[0]["countdown"] == 5


def test_a_task_tried_again_after_a_rate_limit_succeeds(api: MockApi) -> None:
    api.reply_error(15, "Rate limit exceeded").reply({"100042": {"saved": True, "errors": []}})
    newsman = tasks(api)

    # Run here, the way a worker does it: a task that asks to be tried again is run again.
    result = newsman.sync_orders.apply(args=(1000, [ORDER]), throw=False)

    assert result.get() == {"100042": {"saved": True, "errors": []}}
    assert len(api.requests) == 2


def test_another_api_error_fails_the_task_the_way_celery_does(api: MockApi) -> None:
    api.reply_error(403, "Access denied")

    with pytest.raises(ApiError, match="Access denied"):
        tasks(api).sync_orders.delay(1000, [ORDER])
    assert len(api.requests) == 1


def test_an_import_cut_after_a_part_went_through_is_not_tried_again(api: MockApi) -> None:
    api.reply("imp-1").reply_error(15, "Rate limit exceeded")
    newsman = NewsmanTasks(celery_app(), token="1-testkey", transport=api)
    rows = [{"email": f"sdk-{number}@newsman.dev", "note": "x" * 600} for number in range(4)]

    # Two rows fit in one call here, so the second call is the one NewsMAN refuses.
    import newsman_bridge_celery

    original = newsman_bridge_celery.SubscriberImporter

    def small(client: Newsman) -> Any:
        return original(client, lines_per_call=2)

    newsman_bridge_celery.SubscriberImporter = small  # type: ignore[assignment,misc]
    try:
        with pytest.raises(ImportInterruptedError) as raised:
            newsman.import_subscribers.delay(1000, rows)
    finally:
        newsman_bridge_celery.SubscriberImporter = original  # type: ignore[misc]

    assert raised.value.import_ids == ("imp-1",)
    assert len(api.requests) == 2


def test_the_client_is_one_per_process_and_can_be_given_by_the_project(api: MockApi) -> None:
    newsman = tasks(api)
    assert newsman.client() is newsman.client()

    own = Newsman("3-projectkey", transport=api)
    given = NewsmanTasks(celery_app(), client=lambda: own)
    api.reply({})
    given.sync_orders.delay(1000, [ORDER])

    assert given.client() is own
    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 3-projectkey"


def test_a_forked_worker_gets_a_client_of_its_own(api: MockApi) -> None:
    newsman = tasks(api)
    first = newsman.client()
    newsman._pid = -1  # as after a fork: the process id changed

    assert newsman.client() is not first


def test_a_token_and_a_client_together_are_refused(api: MockApi) -> None:
    with pytest.raises(ValueError, match="not both"):
        NewsmanTasks(celery_app(), token="1-testkey", client=lambda: Newsman("1-testkey"))


def test_tasks_without_an_account_say_so_when_they_run() -> None:
    newsman = NewsmanTasks(celery_app())

    with pytest.raises(RuntimeError, match="not configured"):
        newsman.sync_orders.delay(1000, [ORDER])
