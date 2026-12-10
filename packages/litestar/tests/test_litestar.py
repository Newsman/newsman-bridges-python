# No "from __future__ import annotations" here: Litestar reads the annotations of a handler.

import asyncio
import json
from typing import Any
from urllib.parse import urlencode

import pytest
from litestar import Litestar, Response, get, post
from litestar.background_tasks import BackgroundTask
from litestar.di import Provide
from litestar.testing import TestClient
from newsman.testing import MockApi
from newsman.webhook import WebhookEvent

from newsman_bridge_litestar import NewsmanClient, NewsmanMailer, NewsmanPlugin, __version__

REMARKETING_ID = "12345-1234-000000000000000000000000-0123456789abcdef"
SECRET = "a-long-random-text"
EVENTS = [
    {"type": "unsub", "data": {"email": "john@example.org"}},
    {"type": "subscribe", "data": {"email": "ana@example.org"}},
]
FORM = {"content-type": "application/x-www-form-urlencoded"}
EMAIL = {
    "from": "shop@example.org",
    "to": "john@example.org",
    "subject": "Your order",
    "html": "<p>Thank you.</p>",
}


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def plugin(api: MockApi | None = None, **options: Any) -> NewsmanPlugin:
    settings: dict[str, Any] = {
        "token": "1-testkey",
        "list_id": 1000,
        "remarketing_id": REMARKETING_ID,
        "webhook_secret": SECRET,
        **options,
    }
    if api is not None:
        settings["transport"] = api.async_transport

    return NewsmanPlugin(**settings)


def form(events: Any) -> str:
    return urlencode({"newsman_events": events if isinstance(events, str) else json.dumps(events)})


def hook(received: list[WebhookEvent] | None = None, **options: Any) -> TestClient[Litestar]:
    events: list[WebhookEvent] = [] if received is None else received

    return TestClient(Litestar([], plugins=[plugin(on_webhook=events.append, **options)]))


try:
    from litestar.di import NamedDependency

    Own = NamedDependency[str]
except ImportError:  # Litestar before 2.23
    Own = str  # type: ignore[misc]


@get("/lists")
async def lists(newsman: NewsmanClient) -> list[dict[str, Any]]:
    return await newsman.list.all()  # type: ignore[return-value]


@get("/same")
async def same(newsman: NewsmanClient) -> dict[str, int]:
    return {"client": id(newsman)}


@post("/send")
async def send(newsman_mailer: NewsmanMailer) -> list[dict[str, Any]]:
    return await newsman_mailer.send(EMAIL)  # type: ignore[arg-type,return-value]


def test_the_client_is_a_dependency_shared_by_the_requests(api: MockApi) -> None:
    newsman = plugin(api)
    api.reply([{"list_id": 1000, "list_name": "Shop"}])

    with TestClient(Litestar([lists, same], plugins=[newsman])) as http:
        assert http.get("/lists").json() == [{"list_id": 1000, "list_name": "Shop"}]
        assert http.get("/same").json() == http.get("/same").json()

    request = api.last_request
    assert request is not None
    assert request.operation == "list.all"
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert f"newsman-bridge-litestar/{__version__}" in request.headers["user-agent"]


def test_the_client_is_closed_when_the_application_stops(api: MockApi) -> None:
    newsman = plugin(api)
    api.reply([])

    with TestClient(Litestar([lists], plugins=[newsman])) as http:
        http.get("/lists")
        assert newsman._client is not None

    assert newsman._client is None


def test_the_mailer_is_a_dependency(api: MockApi) -> None:
    api.reply([{"email": "john@example.org", "send_id": "abc", "status": "queued"}])

    with TestClient(Litestar([send], plugins=[plugin(api, account_id="acc-1")])) as http:
        response = http.post("/send")

    assert response.status_code == 201
    assert response.json()[0]["send_id"] == "abc"
    request = api.last_request
    assert request is not None
    assert request.operation == "transactional.messageSend"
    assert request.params["list_id"] == 1000
    assert request.params["account_id"] == "acc-1"


def test_an_email_is_sent_in_a_background_task(api: MockApi) -> None:
    newsman = plugin(api)

    @post("/orders")
    async def place() -> Response[dict[str, bool]]:
        return Response({"placed": True}, background=BackgroundTask(newsman.send_email, EMAIL))

    api.reply([{"email": "john@example.org", "send_id": "abc", "status": "queued"}])
    with TestClient(Litestar([place], plugins=[newsman])) as http:
        assert http.post("/orders").json() == {"placed": True}

    request = api.last_request
    assert request is not None
    assert request.params["message"]["subject"] == "Your order"


def test_a_dependency_the_application_named_the_same_is_left_alone(api: MockApi) -> None:
    async def own() -> str:
        return "mine"

    @get("/own")
    async def read(newsman: Own) -> dict[str, str]:
        return {"newsman": newsman}

    app = Litestar([read], plugins=[plugin(api)], dependencies={"newsman": Provide(own)})

    with TestClient(app) as http:
        assert http.get("/own").json() == {"newsman": "mine"}


def test_the_dependencies_can_be_given_other_names(api: MockApi) -> None:
    @get("/named")
    async def named(mailing: NewsmanClient) -> list[dict[str, Any]]:
        return await mailing.list.all()  # type: ignore[return-value]

    api.reply([])
    app = Litestar([named], plugins=[plugin(api, client_key="mailing", mailer_key="mailing_mail")])

    with TestClient(app) as http:
        assert http.get("/named").json() == []


def test_the_webhook_route_calls_the_handler_and_stays_out_of_the_api_description() -> None:
    received: list[WebhookEvent] = []

    async def on_event(event: WebhookEvent) -> None:
        await asyncio.sleep(0)
        received.append(event)

    app = Litestar([], plugins=[plugin(on_webhook=on_event)])

    with TestClient(app) as http:
        response = http.post(f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM)
        paths = http.get("/schema/openapi.json").json()["paths"]

    assert response.status_code == 200
    assert response.json() == {"received": 2}
    assert [event.type for event in received] == ["unsub", "subscribe"]
    assert received[0].email == "john@example.org"
    assert received[0].should_stop_sending is True
    assert paths == {}
    assert app.route_reverse("newsman_webhook", secret="x") == "/newsman/webhook/x"


def test_without_a_handler_there_is_no_webhook_route() -> None:
    with TestClient(Litestar([], plugins=[plugin()])) as http:
        assert (
            http.post(f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM).status_code
            == 404
        )


def test_a_wrong_secret_is_answered_404_and_the_handler_is_not_called() -> None:
    received: list[WebhookEvent] = []

    response = hook(received).post("/newsman/webhook/wrong", content=form(EVENTS), headers=FORM)

    assert response.status_code == 404
    assert response.json() == {"error": "Not found"}
    assert received == []


@pytest.mark.parametrize("secret", [None, ""])
def test_without_a_secret_everything_is_answered_404(secret: str | None) -> None:
    http = hook(webhook_secret=secret)

    assert http.post("/newsman/webhook/None", content=form(EVENTS), headers=FORM).status_code == 404
    assert http.post("/newsman/webhook/x", content=form(EVENTS), headers=FORM).status_code == 404


@pytest.mark.parametrize("value", ["not JSON", "12", '"text"'])
def test_events_that_cannot_be_read_are_answered_400(value: str) -> None:
    response = hook().post(f"/newsman/webhook/{SECRET}", content=form(value), headers=FORM)

    assert response.status_code == 400
    assert response.json() == {"error": "The events cannot be read"}


def test_a_body_over_the_limit_is_answered_400() -> None:
    response = hook(webhook_max_bytes=20).post(
        f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM
    )

    assert response.status_code == 400


def test_a_json_body_is_read_too() -> None:
    received: list[WebhookEvent] = []

    response = hook(received).post(f"/newsman/webhook/{SECRET}", json=EVENTS)

    assert response.json() == {"received": 2}
    assert len(received) == 2


def test_a_call_without_events_is_answered_with_zero_and_only_post_is_accepted() -> None:
    http = hook()

    assert http.post(f"/newsman/webhook/{SECRET}", content="other=x", headers=FORM).json() == {
        "received": 0
    }
    assert http.get(f"/newsman/webhook/{SECRET}").status_code == 405


def test_an_error_in_the_handler_is_answered_500() -> None:
    def failing(event: WebhookEvent) -> None:
        raise LookupError("no such customer")

    http = TestClient(Litestar([], plugins=[plugin(on_webhook=failing)]))

    assert http.post(f"/newsman/webhook/{SECRET}", json=EVENTS).status_code == 500


def test_the_webhook_path_can_be_changed_and_needs_the_secret_part() -> None:
    received: list[WebhookEvent] = []
    http = hook(received, webhook_path="/hooks/{secret:str}/newsman")

    assert http.post(f"/hooks/{SECRET}/newsman", json=EVENTS).json() == {"received": 2}
    with pytest.raises(ValueError, match="secret"):
        plugin(webhook_path="/hooks/newsman")


def test_the_tracking_script_carries_the_id_and_the_nonce() -> None:
    html = plugin().tracking_script(nonce="abc123").track("thanks", {"order": "A<1>"}).render()

    assert REMARKETING_ID in html
    assert 'nonce="abc123"' in html
    assert "A<1>" not in html


def test_the_account_is_read_from_the_environment(api: MockApi) -> None:
    newsman = NewsmanPlugin.from_env(
        {
            "NEWSMAN_API_TOKEN": " 7-envkey ",
            "NEWSMAN_LIST_ID": "2000",
            "NEWSMAN_ACCOUNT_ID": "",
            "NEWSMAN_REMARKETING_ID": REMARKETING_ID,
            "NEWSMAN_WEBHOOK_SECRET": SECRET,
        },
        transport=api.async_transport,
    )
    api.reply([])

    with TestClient(Litestar([lists], plugins=[newsman])) as http:
        http.get("/lists")

    assert newsman.list_id == "2000"
    assert newsman.account_id is None
    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-envkey"


def test_the_user_id_and_the_api_key_can_be_given_apart(api: MockApi) -> None:
    newsman = NewsmanPlugin(user_id=7, api_key="apartkey", transport=api.async_transport)
    api.reply([])

    with TestClient(Litestar([lists], plugins=[newsman])) as http:
        http.get("/lists")

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-apartkey"


def test_a_plugin_without_an_account_starts_and_says_so_at_the_first_use() -> None:
    newsman = NewsmanPlugin.from_env({})

    with TestClient(Litestar([lists], plugins=[newsman])) as http:
        assert http.get("/lists").status_code == 500
    with pytest.raises(RuntimeError, match="not configured"):
        asyncio.run(newsman.client())


def test_the_mailer_needs_a_list_and_the_script_an_id(api: MockApi) -> None:
    newsman = plugin(api, list_id=None, remarketing_id=None)

    with pytest.raises(RuntimeError, match="list_id"):
        asyncio.run(newsman.mailer())
    with pytest.raises(RuntimeError, match="remarketing_id"):
        newsman.tracking_script()


def test_the_token_is_not_in_the_text_of_the_plugin() -> None:
    assert "testkey" not in repr(plugin())
