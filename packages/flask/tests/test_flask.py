from __future__ import annotations

import json
from typing import Any

import pytest
from flask import Flask, render_template_string
from newsman import ApiError
from newsman.email import TransactionalMailer
from newsman.testing import MockApi

from newsman_bridge_flask import FlaskNewsman, __version__, webhook_received

REMARKETING_ID = "12345-1234-000000000000000000000000-0123456789abcdef"
SECRET = "a-long-random-text"
EVENTS = [
    {"type": "unsub", "data": {"email": "john@example.org"}},
    {"type": "subscribe", "data": {"email": "ana@example.org"}},
]


def make_app(api: MockApi | None = None, **config: Any) -> Flask:
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        NEWSMAN_TOKEN="1-testkey",
        NEWSMAN_LIST_ID=1000,
        NEWSMAN_REMARKETING_ID=REMARKETING_ID,
        NEWSMAN_WEBHOOK_SECRET=SECRET,
        NEWSMAN_TRANSPORT=api,
    )
    app.config.update(config)

    return app


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def test_the_client_is_made_from_the_configuration(api: MockApi) -> None:
    app = make_app(api)
    newsman = FlaskNewsman(app)
    api.reply([{"list_id": 1000}])

    with app.app_context():
        assert newsman.client.list.all() == [{"list_id": 1000}]
        assert newsman.client is newsman.client

    request = api.last_request
    assert request is not None
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert f"newsman-bridge-flask/{__version__}" in request.headers["user-agent"]


def test_a_view_uses_the_client(api: MockApi) -> None:
    app = make_app(api)
    newsman = FlaskNewsman(app)

    @app.get("/lists")
    def lists() -> Any:
        return newsman.client.list.all()

    api.reply([{"list_id": 1000}])

    assert app.test_client().get("/lists").get_json() == [{"list_id": 1000}]


def test_the_application_factory_pattern_gives_each_application_its_own_client(
    api: MockApi,
) -> None:
    newsman = FlaskNewsman()
    first, second = make_app(api), make_app(api, NEWSMAN_TOKEN="2-otherkey")
    newsman.init_app(first)
    newsman.init_app(second)
    api.reply([]).reply([])

    with first.app_context():
        one = newsman.client
        one.list.all()
    with second.app_context():
        two = newsman.client
        two.list.all()

    assert one is not two
    assert [request.headers["authorization"] for request in api.requests] == [
        "Bearer 1-testkey",
        "Bearer 2-otherkey",
    ]


def test_the_user_id_and_the_api_key_can_be_given_apart(api: MockApi) -> None:
    app = make_app(api, NEWSMAN_TOKEN=None, NEWSMAN_USER_ID=7, NEWSMAN_API_KEY="abc")
    newsman = FlaskNewsman(app)
    api.reply([])

    with app.app_context():
        newsman.client.list.all()

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-abc"


def test_the_call_settings_reach_the_client(api: MockApi) -> None:
    app = make_app(
        api,
        NEWSMAN_TIMEOUT=7,
        NEWSMAN_MAX_RETRIES=0,
        NEWSMAN_ENDPOINT="https://api.example.org/v2/",
    )
    newsman = FlaskNewsman(app)
    api.reply([])

    with app.app_context():
        newsman.client.list.all()

    request = api.last_request
    assert request is not None
    assert request.timeout == 7
    assert request.url.startswith("https://api.example.org/v2/")


def test_an_application_without_a_token_starts_and_says_so_at_the_first_use() -> None:
    app = make_app(NEWSMAN_TOKEN=None)
    newsman = FlaskNewsman(app)

    with app.app_context(), pytest.raises(RuntimeError, match="NEWSMAN_TOKEN"):
        newsman.client


def test_an_application_the_extension_was_not_given_is_told_so() -> None:
    newsman = FlaskNewsman()

    with make_app().app_context(), pytest.raises(RuntimeError, match="init_app"):
        newsman.client


def test_the_extension_cannot_be_set_up_twice_for_one_application() -> None:
    app = make_app()
    FlaskNewsman(app)

    with pytest.raises(RuntimeError, match="already set up"):
        FlaskNewsman(app)


def test_close_drops_the_client(api: MockApi) -> None:
    app = make_app(api)
    newsman = FlaskNewsman(app)

    with app.app_context():
        before = newsman.client
        newsman.close()
        assert newsman.client is not before
    newsman.close(app)


def test_the_mailer_sends_through_the_list_and_the_account(api: MockApi) -> None:
    app = make_app(api, NEWSMAN_ACCOUNT_ID="acc-1")
    newsman = FlaskNewsman(app)
    api.reply([{"email": "john@example.org", "send_id": "abc", "status": "queued"}])

    with app.app_context():
        mailer = newsman.mailer
        results = mailer.send(
            {
                "from": "shop@example.org",
                "to": "john@example.org",
                "subject": "Your order",
                "html": "<p>Thank you.</p>",
            }
        )

    assert isinstance(mailer, TransactionalMailer)
    assert results[0]["send_id"] == "abc"
    request = api.last_request
    assert request is not None
    assert request.operation == "transactional.messageSend"
    assert request.params["list_id"] == 1000
    assert request.params["account_id"] == "acc-1"


def test_the_mailer_needs_a_list(api: MockApi) -> None:
    app = make_app(api, NEWSMAN_LIST_ID=None)
    newsman = FlaskNewsman(app)

    with app.app_context(), pytest.raises(RuntimeError, match="NEWSMAN_LIST_ID"):
        newsman.mailer


def test_an_api_error_reaches_the_view_as_it_is(api: MockApi) -> None:
    app = make_app(api)
    newsman = FlaskNewsman(app)
    api.reply_error(121, "Subscriber not found")

    with app.app_context(), pytest.raises(ApiError, match="Subscriber not found"):
        newsman.client.subscriber.get_by_email(list_id=1000, email="nobody@example.org")


# -- The tracking script ------------------------------------------------------------------------


def test_the_template_function_prints_the_loader_and_the_page_view() -> None:
    app = make_app()
    FlaskNewsman(app)

    with app.test_request_context():
        html = render_template_string("{{ newsman_tracking() }}")

    assert html.startswith("<script>")
    assert f'l.setAttribute("data-site-id", "{REMARKETING_ID}")' in html
    assert '_nzm.run("send", "pageview");' in html


def test_the_template_function_prints_a_prepared_script_with_its_values_encoded() -> None:
    app = make_app()
    newsman = FlaskNewsman(app)

    with app.test_request_context():
        script = newsman.tracking_script().currency("RON").track("thanks", {"order": "A<1>"})
        html = render_template_string(
            "{{ newsman_tracking(script, nonce='abc123') }}", script=script
        )

    assert html.startswith('<script nonce="abc123">')
    assert '_nzm.run("set", "currencyCode", "RON");' in html
    assert "A\\u003C1\\u003E" in html
    assert "A<1>" not in html


def test_a_variable_the_view_did_not_set_gives_the_plain_script() -> None:
    app = make_app()
    FlaskNewsman(app)

    with app.test_request_context():
        html = render_template_string("{{ newsman_tracking(newsman_script) }}")

    assert REMARKETING_ID in html
    assert "ec:" not in html


def test_the_template_function_prints_nothing_without_a_remarketing_id() -> None:
    app = make_app(NEWSMAN_REMARKETING_ID=None)
    newsman = FlaskNewsman(app)

    with app.test_request_context():
        assert render_template_string("{{ newsman_tracking() }}") == ""
        with pytest.raises(RuntimeError, match="NEWSMAN_REMARKETING_ID"):
            newsman.tracking_script()


def test_the_template_function_refuses_what_is_not_a_tracking_script() -> None:
    app = make_app()
    FlaskNewsman(app)

    with app.test_request_context(), pytest.raises(TypeError, match="TrackingScript"):
        render_template_string("{{ newsman_tracking('<script>alert(1)</script>') }}")


# -- The webhook --------------------------------------------------------------------------------


@pytest.fixture
def shop() -> Flask:
    app = make_app()
    FlaskNewsman(app)

    return app


def listen(app: Flask) -> list[Any]:
    received: list[Any] = []

    def listener(sender: Flask, event: Any, **_: Any) -> None:
        received.append((sender, event))

    webhook_received.connect(listener, sender=app, weak=False)

    return received


def test_every_event_is_sent_as_a_signal(shop: Flask) -> None:
    received = listen(shop)

    response = shop.test_client().post(
        f"/newsman/webhook/{SECRET}", data={"newsman_events": json.dumps(EVENTS)}
    )

    assert response.status_code == 200
    assert response.get_json() == {"received": 2}
    assert [event.type for _, event in received] == ["unsub", "subscribe"]
    assert received[0][0] is shop
    assert received[0][1].email == "john@example.org"
    assert received[0][1].should_stop_sending is True


def test_a_wrong_secret_is_answered_404_and_nothing_is_sent(shop: Flask) -> None:
    received = listen(shop)

    response = shop.test_client().post(
        "/newsman/webhook/wrong", data={"newsman_events": json.dumps(EVENTS)}
    )

    assert response.status_code == 404
    assert received == []


def test_without_a_secret_there_is_no_route() -> None:
    app = make_app(NEWSMAN_WEBHOOK_SECRET=None)
    FlaskNewsman(app)

    response = app.test_client().post("/newsman/webhook/None", data={"newsman_events": "[]"})

    assert response.status_code == 404
    assert [rule.endpoint for rule in app.url_map.iter_rules()] == ["static"]


@pytest.mark.parametrize("value", ["not JSON", "12", '"text"'])
def test_events_that_cannot_be_read_are_answered_400(shop: Flask, value: str) -> None:
    response = shop.test_client().post(f"/newsman/webhook/{SECRET}", data={"newsman_events": value})

    assert response.status_code == 400
    assert response.get_json() == {"error": "The events cannot be read"}


def test_a_call_without_events_is_answered_with_zero(shop: Flask) -> None:
    response = shop.test_client().post(f"/newsman/webhook/{SECRET}", data={"other": "x"})

    assert response.get_json() == {"received": 0}


def test_only_post_is_accepted(shop: Flask) -> None:
    assert shop.test_client().get(f"/newsman/webhook/{SECRET}").status_code == 405


def test_the_path_of_the_route_can_be_changed() -> None:
    app = make_app(NEWSMAN_WEBHOOK_PATH="hooks/newsman/")
    FlaskNewsman(app)

    response = app.test_client().post(f"/hooks/newsman/{SECRET}", data={"newsman_events": "[]"})

    assert response.get_json() == {"received": 0}
    with app.test_request_context():
        from flask import url_for

        assert url_for("newsman.webhook", secret=SECRET) == f"/hooks/newsman/{SECRET}"


def test_the_signal_of_one_application_is_not_heard_by_another() -> None:
    first, second = make_app(), make_app()
    FlaskNewsman(first)
    FlaskNewsman(second)
    received = listen(first)

    second.test_client().post(
        f"/newsman/webhook/{SECRET}", data={"newsman_events": json.dumps(EVENTS)}
    )

    assert received == []
