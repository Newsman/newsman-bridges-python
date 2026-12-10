from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from newsman import ApiError, RateLimitError, ServerError
from newsman.testing import MockApi

from newsman_bridge_airflow import NewsmanHook, __version__
from newsman_bridge_airflow._compat import AirflowFailException

Connection = Callable[..., None]


def test_the_token_of_the_connection_authorises_the_calls(api: MockApi) -> None:
    api.reply([{"list_id": "1000", "list_name": "Main"}])

    lists = NewsmanHook().call("list.all")

    assert lists == [{"list_id": "1000", "list_name": "Main"}]
    request = api.last_request
    assert request is not None
    assert request.operation == "list.all"
    assert request.headers["authorization"] == "Bearer 77-s3cr3tk3y"


def test_the_calls_carry_the_name_of_the_bridge(api: MockApi) -> None:
    api.reply(3)

    NewsmanHook().call("list.count", {"list_id": 1000})

    assert api.last_request is not None
    assert f"newsman-bridge-airflow/{__version__}" in api.last_request.headers["user-agent"]


def test_login_and_password_are_taken_as_user_id_and_api_key(
    api: MockApi, connection: Connection
) -> None:
    connection("newsman_shop", login="55", password="otherk3y")
    api.reply([])

    NewsmanHook("newsman_shop").call("list.all")

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 55-otherk3y"


def test_a_connection_written_as_a_uri_works(api: MockApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIRFLOW_CONN_NEWSMAN_URI", "newsman://:77-s3cr3tk3y@/?list_id=7&timeout=12")
    api.reply("imp-1")
    hook = NewsmanHook("newsman_uri")

    hook.import_subscribers([{"email": "ana@newsman.dev"}])

    request = api.last_request
    assert request is not None
    assert request.headers["authorization"] == "Bearer 77-s3cr3tk3y"
    assert request.params["list_id"] == 7
    assert request.timeout == 12.0


def test_the_endpoint_and_the_timeout_come_from_the_extra(
    api: MockApi, connection: Connection
) -> None:
    connection(extra={"endpoint": "https://api.example.test/v2/", "timeout": 45})
    api.reply([])

    NewsmanHook().call("list.all")

    request = api.last_request
    assert request is not None
    assert request.url.startswith("https://api.example.test/v2/")
    assert request.timeout == 45.0


def test_extra_fields_left_empty_in_the_form_are_ignored(
    api: MockApi, connection: Connection
) -> None:
    connection(extra={"list_id": "", "endpoint": "", "timeout": None})
    api.reply([])
    hook = NewsmanHook()

    hook.call("list.all")

    request = api.last_request
    assert request is not None
    assert request.url.startswith("https://api.newsman.app/")
    assert request.timeout == 30.0
    assert hook.list_id is None


def test_the_client_is_made_once(api: MockApi) -> None:
    hook = NewsmanHook()

    assert hook.get_conn() is hook.get_conn()


def test_client_options_reach_the_client(api: MockApi) -> None:
    api.reply([])

    NewsmanHook(client_options={"timeout": 5}).call("list.all")

    assert api.last_request is not None
    assert api.last_request.timeout == 5.0


def test_a_connection_without_a_token_fails_without_another_try(
    api: MockApi, connection: Connection
) -> None:
    connection(password="")

    with pytest.raises(AirflowFailException, match="'newsman_default' cannot be used"):
        NewsmanHook().get_conn()

    assert api.requests == []


def test_a_token_in_the_wrong_form_fails_and_is_not_shown(
    api: MockApi, connection: Connection
) -> None:
    connection(password="notatokens3cr3t")

    with pytest.raises(AirflowFailException) as raised:
        NewsmanHook().call("list.all")

    assert "<user_id>-<api_key>" in str(raised.value)
    assert "notatokens3cr3t" not in str(raised.value)
    assert "notatokens3cr3t" not in repr(raised.value.__cause__)


def test_a_timeout_that_is_not_a_number_fails_without_another_try(
    api: MockApi, connection: Connection
) -> None:
    connection(extra={"timeout": "soon"})

    with pytest.raises(AirflowFailException, match="timeout must be greater than zero"):
        NewsmanHook().get_conn()


def test_the_default_list_of_the_connection_is_used_when_none_is_given(api: MockApi) -> None:
    api.reply("imp-1")
    hook = NewsmanHook()

    import_ids = hook.import_subscribers([{"email": "ana@newsman.dev"}], segments=[7, "tag_vip"])

    assert hook.list_id == 1000
    assert import_ids == ["imp-1"]
    request = api.last_request
    assert request is not None
    assert request.operation == "import.jsonl"
    assert request.params["list_id"] == 1000
    assert request.params["segments"] == [7, "tag_vip"]


def test_a_list_given_as_text_is_sent_as_a_number(api: MockApi) -> None:
    api.reply({"100042": {"saved": True, "errors": []}})

    NewsmanHook().sync_orders([{"order_no": "100042"}], list_id="2000")

    assert api.last_request is not None
    assert api.last_request.params["list_id"] == 2000


def test_no_list_at_all_fails_before_anything_is_sent(api: MockApi, connection: Connection) -> None:
    connection()

    with pytest.raises(AirflowFailException, match="No NewsMAN list was named"):
        NewsmanHook().sync_orders([{"order_no": "100042"}])

    assert api.requests == []


def test_import_statuses_asks_once_for_each_import(api: MockApi) -> None:
    api.reply({"status": "finished", "total_rows": 2}).reply({"status": "running"})

    statuses = NewsmanHook().import_statuses(["imp-1", "imp-2"])

    assert statuses == {
        "imp-1": {"status": "finished", "total_rows": 2},
        "imp-2": {"status": "running"},
    }
    assert [request.operation for request in api.requests] == ["import.status", "import.status"]


def test_a_rate_limit_is_raised_as_it_is_so_airflow_can_try_again(api: MockApi) -> None:
    api.reply_error(15, "Rate limit exceeded")

    with pytest.raises(RateLimitError) as raised:
        NewsmanHook().call("subscriber.saveSubscribe", {"list_id": 1000})

    assert not isinstance(raised.value, AirflowFailException)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (403, "Invalid API Key"),
        (403, "API method list.all not allowed for this key"),
        (404, "Unknown method nothing"),
        (407, "Missing required param list_id"),
    ],
)
def test_an_error_no_later_try_can_repair_fails_without_another_try(
    api: MockApi, code: int, message: str
) -> None:
    api.reply_error(code, message)

    with pytest.raises(AirflowFailException, match=message) as raised:
        NewsmanHook().call("subscriber.saveSubscribe", {"list_id": 1000})

    assert isinstance(raised.value.__cause__, ApiError)


def test_any_other_error_is_raised_as_it_is(api: MockApi) -> None:
    api.reply_error(500, "Internal error")

    with pytest.raises(ServerError):
        NewsmanHook().call("subscriber.saveSubscribe", {"list_id": 1000})


def test_an_import_cut_after_a_part_went_through_is_not_tried_again(api: MockApi) -> None:
    api.reply("imp-1").reply_error(15, "Rate limit exceeded")
    rows: Any = ({"email": f"user{number}@newsman.dev"} for number in range(50_001))

    with pytest.raises(AirflowFailException, match="Imports already queued: imp-1") as raised:
        NewsmanHook().import_subscribers(rows)

    assert "50000 subscriber" in str(raised.value)
    assert len(api.requests) == 2


def test_the_connection_test_reads_the_lists(api: MockApi) -> None:
    api.reply([{"list_id": "1000", "list_name": "Main"}, {"list_id": "1001", "list_name": "B"}])

    assert NewsmanHook().test_connection() == (
        True,
        "Connected to NewsMAN. The account has 2 list(s).",
    )
    assert api.last_request is not None
    assert api.last_request.operation == "list.all"


def test_the_connection_test_says_why_it_failed(api: MockApi) -> None:
    api.reply_error(403, "Invalid API Key")

    assert NewsmanHook().test_connection() == (False, "Invalid API Key")


def test_the_connection_test_checks_the_default_list(api: MockApi) -> None:
    api.reply([{"list_id": "2000", "list_name": "Other"}])

    working, message = NewsmanHook().test_connection()

    assert not working
    assert "no list with the id 1000" in message


def test_the_token_is_never_logged(
    api: MockApi, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level("DEBUG")
    api.reply([]).reply_error(15, "Rate limit exceeded")
    hook = NewsmanHook()

    hook.call("list.all")
    with pytest.raises(RateLimitError):
        hook.call("subscriber.saveSubscribe", {"list_id": 1000})

    output = capsys.readouterr()
    logged = caplog.text + output.out + output.err
    assert "rate limit was reached" in logged
    assert "s3cr3tk3y" not in logged
    assert "s3cr3tk3y" not in repr(hook) + repr(hook.get_conn()) + repr(vars(hook))
