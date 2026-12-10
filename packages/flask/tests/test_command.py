from __future__ import annotations

import json
from typing import Any

import pytest
from flask import Flask
from newsman.testing import MockApi

from newsman_bridge_flask import FlaskNewsman, __version__


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def make_app(api: MockApi, **config: Any) -> Flask:
    app = Flask(__name__)
    app.config.update(TESTING=True, NEWSMAN_TOKEN="1-testkey", NEWSMAN_TRANSPORT=api)
    app.config.update(config)
    FlaskNewsman(app)

    return app


def run(app: Flask, *arguments: str) -> Any:
    return app.test_cli_runner().invoke(args=["newsman", *arguments])


def test_the_command_is_added_to_the_application(api: MockApi) -> None:
    assert "newsman" in make_app(api).cli.commands


def test_a_call_goes_out_with_the_token_and_the_client_options_of_the_application(
    api: MockApi,
) -> None:
    api.reply([{"list_id": 1000, "list_name": "Shop"}])

    result = run(make_app(api, NEWSMAN_TIMEOUT=7), "api", "list.all", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"list_id": 1000, "list_name": "Shop"}]
    request = api.last_request
    assert request is not None
    assert request.operation == "list.all"
    assert request.headers["authorization"] == "Bearer 1-testkey"
    assert request.timeout == 7
    agent = request.headers["user-agent"]
    assert f"newsman-bridge-flask/{__version__}" in agent
    assert agent.endswith("cli")


def test_the_options_of_the_tool_are_handed_to_it_untouched(api: MockApi) -> None:
    app = make_app(api)

    version = run(app, "--version")
    helped = run(app, "help")
    described = run(app, "describe", "list.all", "--json")

    assert version.exit_code == 0
    assert "newsman-sdk" in version.output
    assert "list-methods" in helped.output
    assert json.loads(described.stdout)["id"] == "list.all"
    assert api.requests == []


def test_the_doctor_says_the_token_comes_from_the_application(api: MockApi) -> None:
    api.reply([])

    result = run(make_app(api), "doctor")

    assert "the configuration of the Flask application (NEWSMAN_TOKEN)" in result.output
    assert "testkey" not in result.output


def test_a_token_on_the_command_line_wins_over_the_configuration(api: MockApi) -> None:
    api.reply([])

    run(make_app(api), "api", "list.all", "--json", "--token=7-otherkey")

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-otherkey"


def test_the_user_id_and_the_api_key_given_apart_make_the_token(api: MockApi) -> None:
    api.reply([])
    app = make_app(api, NEWSMAN_TOKEN=None, NEWSMAN_USER_ID=5, NEWSMAN_API_KEY="apartkey")

    run(app, "api", "list.all", "--json")

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 5-apartkey"


def test_the_exit_code_of_the_tool_is_the_exit_code_of_the_command(api: MockApi) -> None:
    app = make_app(api)
    api.reply_error(403, "Access denied")

    unknown = run(app, "api", "no.such")
    refused = run(app, "api", "list.all")

    assert unknown.exit_code != 0
    assert refused.exit_code != 0
    assert "Access denied" in refused.output
    assert len(api.requests) == 1


def test_without_a_token_the_tool_says_what_to_do(
    api: MockApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    for name in ("NEWSMAN_API_TOKEN", "NEWSMAN_USER_ID", "NEWSMAN_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEWSMAN_CONFIG", str(tmp_path / "profiles.json"))

    result = run(make_app(api, NEWSMAN_TOKEN=None), "api", "list.all")

    assert result.exit_code != 0
    assert "No NewsMAN token is configured" in result.output
    assert api.requests == []
