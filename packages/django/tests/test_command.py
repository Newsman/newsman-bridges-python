from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command, get_commands
from django.test import override_settings
from newsman.testing import MockApi

from newsman_bridge_django import __version__


def run(*arguments: str) -> tuple[str, str]:
    out, err = io.StringIO(), io.StringIO()
    call_command("newsman", *arguments, stdout=out, stderr=err)

    return out.getvalue(), err.getvalue()


def test_the_command_is_found_by_django() -> None:
    assert get_commands()["newsman"] == "newsman_bridge_django"


def test_a_call_goes_out_with_the_token_and_the_client_options_of_the_settings(
    api: MockApi,
) -> None:
    api.reply([{"list_id": 1000, "list_name": "Shop"}])

    out, _ = run("api", "list.all", "--json")

    assert json.loads(out) == [{"list_id": 1000, "list_name": "Shop"}]
    request = api.last_request
    assert request is not None
    assert request.operation == "list.all"
    assert request.headers["authorization"] == "Bearer 1-testkey"
    agent = request.headers["user-agent"]
    assert f"newsman-bridge-django/{__version__}" in agent
    assert agent.endswith("cli")


def test_the_friendly_commands_work_too(api: MockApi) -> None:
    api.reply([{"list_id": 1000, "list_name": "Shop"}])

    out, _ = run("lists")

    assert "1000" in out
    assert "Shop" in out


def test_the_doctor_says_the_token_comes_from_the_django_setting(api: MockApi) -> None:
    api.reply([])

    out, _ = run("doctor")

    assert "the NEWSMAN setting of the Django project" in out
    assert "testkey" not in out


def test_a_token_on_the_command_line_wins_over_the_setting(api: MockApi) -> None:
    api.reply([])

    run("api", "list.all", "--json", "--token=7-otherkey")

    assert api.last_request is not None
    assert api.last_request.headers["authorization"] == "Bearer 7-otherkey"


def test_nothing_is_sent_for_a_command_that_only_explains(api: MockApi) -> None:
    out, _ = run("describe", "subscriber.saveSubscribe")

    assert "subscriber.saveSubscribe" in out
    assert api.requests == []


def test_an_exit_code_of_the_tool_becomes_a_command_error(api: MockApi) -> None:
    with pytest.raises(CommandError) as raised:
        run("api", "no.such")

    assert raised.value.returncode != 0
    assert api.requests == []


def test_an_error_of_newsman_is_shown_and_ends_with_its_exit_code(api: MockApi) -> None:
    api.reply_error(403, "Access denied")
    out, err = io.StringIO(), io.StringIO()

    with pytest.raises(CommandError):
        call_command("newsman", "api", "list.all", stdout=out, stderr=err)

    assert "Access denied" in err.getvalue()


def test_without_a_token_in_the_settings_the_tool_says_what_to_do(
    api: MockApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # No token in the environment and no profile file either.
    monkeypatch.delenv("NEWSMAN_API_TOKEN", raising=False)
    monkeypatch.delenv("NEWSMAN_USER_ID", raising=False)
    monkeypatch.delenv("NEWSMAN_PROFILE", raising=False)
    monkeypatch.setenv("NEWSMAN_CONFIG", str(tmp_path / "profiles.json"))
    out, err = io.StringIO(), io.StringIO()

    with override_settings(NEWSMAN={"TRANSPORT": api}), pytest.raises(CommandError):
        call_command("newsman", "api", "list.all", stdout=out, stderr=err)

    assert "No NewsMAN token is configured" in err.getvalue()
    assert api.requests == []


def test_manage_py_hands_every_argument_to_the_tool(tmp_path: Path) -> None:
    project = tmp_path / "project_settings.py"
    project.write_text(
        'SECRET_KEY = "x"\n'
        'INSTALLED_APPS = ["newsman_bridge_django"]\n'
        'NEWSMAN = {"TOKEN": "1-testkey"}\n'
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(tmp_path),
        "DJANGO_SETTINGS_MODULE": "project_settings",
        "NEWSMAN_CONFIG": str(tmp_path / "profiles.json"),
    }

    version = subprocess.run(
        [sys.executable, "-m", "django", "newsman", "--version"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    described = subprocess.run(
        [sys.executable, "-m", "django", "newsman", "describe", "list.all", "--json"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    unknown = subprocess.run(
        [sys.executable, "-m", "django", "newsman", "api", "no.such"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert version.returncode == 0, version.stderr
    assert "newsman-sdk" in version.stdout
    assert json.loads(described.stdout)["id"] == "list.all"
    assert unknown.returncode != 0
    assert "testkey" not in unknown.stdout + unknown.stderr
