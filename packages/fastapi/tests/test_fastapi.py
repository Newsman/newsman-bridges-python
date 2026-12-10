# No "from __future__ import annotations" here: FastAPI reads the annotations of a route, and
# the dependencies below are local names of each test.

import asyncio
import json
from typing import Annotated, Any
from urllib.parse import urlencode

import pytest
from fastapi import BackgroundTasks, Depends, FastAPI
from newsman import AsyncNewsman
from newsman.email import AsyncTransactionalMailer
from newsman.testing import MockApi
from newsman.webhook import WebhookEvent
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from newsman_bridge_fastapi import NewsmanBridge, __version__

REMARKETING_ID = "12345-1234-000000000000000000000000-0123456789abcdef"
SECRET = "a-long-random-text"
EVENTS = [
    {"type": "unsub", "data": {"email": "john@example.org"}},
    {"type": "subscribe", "data": {"email": "ana@example.org"}},
]
FORM = {"content-type": "application/x-www-form-urlencoded"}


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def bridge(api: MockApi | None = None, **options: Any) -> NewsmanBridge:
    settings: dict[str, Any] = {
        "token": "1-testkey",
        "list_id": 1000,
        "remarketing_id": REMARKETING_ID,
        "webhook_secret": SECRET,
        **options,
    }
    if api is not None:
        settings["transport"] = api.async_transport

    return NewsmanBridge(**settings)


def form(events: Any) -> str:
    return urlencode({"newsman_events": events if isinstance(events, str) else json.dumps(events)})


# -- FastAPI ------------------------------------------------------------------------------------


def test_the_client_is_a_dependency_shared_by_the_requests(api: MockApi) -> None:
    newsman = bridge(api)
    app = FastAPI(lifespan=newsman.lifespan)
    seen: list[AsyncNewsman] = []

    @app.get("/lists")
    async def lists(client: Annotated[AsyncNewsman, Depends(newsman.client)]) -> Any:
        seen.append(client)

        return await client.list.all()

    api.reply([{"list_id": 1000}]).reply([{"list_id": 1000}])
    with TestClient(app) as http:
        assert http.get("/lists").json() == [{"list_id": 1000}]
        assert http.get("/lists").json() == [{"list_id": 1000}]

    assert seen[0] is seen[1]
    request = api.last_request
    assert request is not None
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert f"newsman-bridge-fastapi/{__version__}" in request.headers["user-agent"]


def test_the_lifespan_closes_the_client_when_the_application_stops(api: MockApi) -> None:
    newsman = bridge(api)
    app = FastAPI(lifespan=newsman.lifespan)
    closed: list[bool] = []

    @app.get("/touch")
    async def touch(client: Annotated[AsyncNewsman, Depends(newsman.client)]) -> dict[str, bool]:
        original = client.aclose

        async def aclose() -> None:
            closed.append(True)
            await original()

        client.aclose = aclose  # type: ignore[method-assign]

        return {"ok": True}

    with TestClient(app) as http:
        http.get("/touch")
        assert closed == []

    assert closed == [True]
    assert newsman._client is None


def test_an_email_is_sent_in_a_background_task(api: MockApi) -> None:
    newsman = bridge(api, account_id="acc-1")
    app = FastAPI(lifespan=newsman.lifespan)

    @app.post("/orders")
    async def place(background: BackgroundTasks) -> dict[str, bool]:
        background.add_task(
            newsman.send_email,
            {
                "from": "shop@example.org",
                "to": "john@example.org",
                "subject": "Your order",
                "html": "<p>Thank you.</p>",
            },
        )

        return {"placed": True}

    api.reply([{"email": "john@example.org", "send_id": "abc", "status": "queued"}])
    with TestClient(app) as http:
        assert http.post("/orders").json() == {"placed": True}

    request = api.last_request
    assert request is not None
    assert request.operation == "transactional.messageSend"
    assert request.params["list_id"] == 1000
    assert request.params["account_id"] == "acc-1"
    assert request.params["message"]["subject"] == "Your order"


def test_the_mailer_is_a_dependency(api: MockApi) -> None:
    newsman = bridge(api)
    app = FastAPI()

    @app.get("/kind")
    async def kind(mailer: Annotated[AsyncTransactionalMailer, Depends(newsman.mailer)]) -> Any:
        return {"list": mailer.list_id}

    with TestClient(app) as http:
        assert http.get("/kind").json() == {"list": 1000}


def test_the_webhook_route_calls_the_handler_and_stays_out_of_the_api_description() -> None:
    newsman = bridge()
    received: list[WebhookEvent] = []

    async def on_event(event: WebhookEvent) -> None:
        await asyncio.sleep(0)
        received.append(event)

    app = FastAPI()
    app.router.routes.append(newsman.webhook_route(on_event))

    with TestClient(app) as http:
        response = http.post(f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM)
        paths = http.get("/openapi.json").json()["paths"]

    assert response.status_code == 200
    assert response.json() == {"received": 2}
    assert [event.type for event in received] == ["unsub", "subscribe"]
    assert received[0].email == "john@example.org"
    assert received[0].should_stop_sending is True
    assert paths == {}
    assert app.url_path_for("newsman_webhook", secret="x") == "/newsman/webhook/x"


# -- Starlette alone ----------------------------------------------------------------------------


def starlette_app(newsman: NewsmanBridge, received: list[WebhookEvent]) -> Starlette:
    async def lists(request: Request) -> JSONResponse:
        client = await newsman.client()

        return JSONResponse(await client.list.all())

    async def page(request: Request) -> HTMLResponse:
        script = newsman.tracking_script(nonce="abc123").track("thanks", {"order": "A<1>"})

        return HTMLResponse(f"<html><body>{script.render()}</body></html>")

    return Starlette(
        routes=[
            Route("/lists", lists),
            Route("/page", page),
            newsman.webhook_route(received.append, path="/hooks/{secret}/newsman"),
        ],
        lifespan=newsman.lifespan,
    )


def test_everything_works_in_a_plain_starlette_application(api: MockApi) -> None:
    newsman = bridge(api)
    received: list[WebhookEvent] = []
    api.reply([{"list_id": 1000}])

    with TestClient(starlette_app(newsman, received)) as http:
        assert http.get("/lists").json() == [{"list_id": 1000}]
        html = http.get("/page").text
        hook = http.post(f"/hooks/{SECRET}/newsman", content=form(EVENTS), headers=FORM)

    assert '<script nonce="abc123">' in html
    assert "A\\u003C1\\u003E" in html
    assert hook.json() == {"received": 2}
    assert [event.type for event in received] == ["unsub", "subscribe"]


def hook(newsman: NewsmanBridge, received: list[WebhookEvent] | None = None, **route: Any) -> Any:
    events: list[WebhookEvent] = [] if received is None else received

    return TestClient(Starlette(routes=[newsman.webhook_route(events.append, **route)]))


def test_a_wrong_secret_is_answered_404_and_the_handler_is_not_called() -> None:
    received: list[WebhookEvent] = []

    response = hook(bridge(), received).post(
        "/newsman/webhook/wrong", content=form(EVENTS), headers=FORM
    )

    assert response.status_code == 404
    assert received == []


@pytest.mark.parametrize("secret", [None, ""])
def test_without_a_secret_everything_is_answered_404(secret: str | None) -> None:
    received: list[WebhookEvent] = []

    response = hook(bridge(webhook_secret=secret), received).post(
        f"/newsman/webhook/{secret}", content=form(EVENTS), headers=FORM
    )

    assert response.status_code == 404
    assert received == []


@pytest.mark.parametrize("value", ["not JSON", "12", '"text"'])
def test_events_that_cannot_be_read_are_answered_400(value: str) -> None:
    response = hook(bridge()).post(f"/newsman/webhook/{SECRET}", content=form(value), headers=FORM)

    assert response.status_code == 400
    assert response.json() == {"error": "The events cannot be read"}


def test_a_body_over_the_limit_is_answered_400() -> None:
    response = hook(bridge(), max_bytes=20).post(
        f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM
    )

    assert response.status_code == 400


def test_a_json_body_is_read_too() -> None:
    received: list[WebhookEvent] = []

    response = hook(bridge(), received).post(f"/newsman/webhook/{SECRET}", json=EVENTS)

    assert response.json() == {"received": 2}
    assert len(received) == 2


def test_a_call_without_events_is_answered_with_zero_and_only_post_is_accepted() -> None:
    http = hook(bridge())

    assert http.post(f"/newsman/webhook/{SECRET}", content="other=x", headers=FORM).json() == {
        "received": 0
    }
    assert http.get(f"/newsman/webhook/{SECRET}").status_code == 405


def test_an_error_in_the_handler_is_not_hidden() -> None:
    def broken(event: WebhookEvent) -> None:
        raise RuntimeError("the handler failed")

    http = TestClient(Starlette(routes=[bridge().webhook_route(broken)]))

    with pytest.raises(RuntimeError, match="the handler failed"):
        http.post(f"/newsman/webhook/{SECRET}", content=form(EVENTS), headers=FORM)


def test_the_path_of_the_route_needs_the_secret_part() -> None:
    with pytest.raises(ValueError, match="secret"):
        bridge().webhook_route(print, path="/newsman/webhook")


# -- The bridge itself --------------------------------------------------------------------------


def test_the_account_is_read_from_the_environment(api: MockApi) -> None:
    environ = {
        "NEWSMAN_API_TOKEN": " 7-abc ",
        "NEWSMAN_LIST_ID": "1000",
        "NEWSMAN_ACCOUNT_ID": "acc-9",
        "NEWSMAN_REMARKETING_ID": REMARKETING_ID,
        "NEWSMAN_WEBHOOK_SECRET": SECRET,
        "NEWSMAN_API_ENDPOINT": "",
        "OTHER": "x",
    }
    newsman = NewsmanBridge.from_env(environ, transport=api.async_transport, timeout=7)
    api.reply([])

    async def work() -> None:
        client = await newsman.client()
        await client.list.all()
        await newsman.aclose()

    asyncio.run(work())

    request = api.last_request
    assert request is not None
    assert request.headers["authorization"] == "Bearer 7-abc"
    assert request.timeout == 7
    assert (newsman.list_id, newsman.account_id) == ("1000", "acc-9")
    assert newsman.tracking_script().remarketing_id == REMARKETING_ID


def test_the_user_id_and_the_api_key_can_be_given_apart(api: MockApi) -> None:
    environ = {"NEWSMAN_USER_ID": "7", "NEWSMAN_API_KEY": "abc"}
    newsman = NewsmanBridge.from_env(environ, transport=api.async_transport)
    api.reply([])

    async def work() -> None:
        await (await newsman.client()).list.all()

    asyncio.run(work())

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-abc"


def test_a_bridge_without_an_account_starts_and_says_so_at_the_first_use() -> None:
    newsman = NewsmanBridge.from_env({})

    with pytest.raises(RuntimeError, match="NEWSMAN_API_TOKEN"):
        asyncio.run(newsman.client())


def test_the_mailer_needs_a_list_and_the_script_an_id(api: MockApi) -> None:
    newsman = bridge(api, list_id=None, remarketing_id=None)

    with pytest.raises(RuntimeError, match="list_id"):
        asyncio.run(newsman.mailer())
    with pytest.raises(RuntimeError, match="remarketing_id"):
        newsman.tracking_script()


def test_the_token_is_not_in_the_text_of_the_bridge() -> None:
    assert "testkey" not in repr(bridge())


def test_a_closed_bridge_makes_a_new_client_at_the_next_use(api: MockApi) -> None:
    newsman = bridge(api)

    async def work() -> bool:
        first = await newsman.client()
        await newsman.aclose()
        await newsman.aclose()

        return (await newsman.client()) is not first

    assert asyncio.run(work()) is True
