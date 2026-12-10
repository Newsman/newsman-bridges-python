"""``flask newsman ...``: the NewsMAN command line tool, on the account of the application.

    flask newsman doctor
    flask newsman lists
    flask newsman describe subscriber.saveSubscribe
    flask newsman help

It is the ``newsman`` tool of the SDK. The token comes from the configuration of the
application (``NEWSMAN_TOKEN``), and so do the other client options (endpoint, timeout, ...).
"""

from __future__ import annotations

import os
from typing import Any

import click
from flask import current_app
from flask.cli import with_appcontext
from newsman import Newsman
from newsman.cli import TOKEN_SOURCE, Application

__all__ = ["command", "run_tool"]


def run_tool(arguments: list[str], **streams: Any) -> int:
    """Runs the NewsMAN tool with the account of the current application.

    :param arguments: The command line of the tool, for example ``["lists", "--json"]``
    :param streams: ``stdout`` / ``stderr`` / ``stdin`` of ``newsman.cli.Application``, for tests
    :returns: The exit code of the tool
    """
    from . import _state

    config = current_app.config
    environment = dict(os.environ)
    token = config.get("NEWSMAN_TOKEN")
    if not token and config.get("NEWSMAN_USER_ID") and config.get("NEWSMAN_API_KEY"):
        token = f"{config['NEWSMAN_USER_ID']}-{config['NEWSMAN_API_KEY']}"
    if token:
        environment["NEWSMAN_API_TOKEN"] = str(token)
        environment[TOKEN_SOURCE] = "the configuration of the Flask application (NEWSMAN_TOKEN)"
    if config.get("NEWSMAN_ENDPOINT"):
        environment["NEWSMAN_API_ENDPOINT"] = str(config["NEWSMAN_ENDPOINT"])
    state = _state()

    def create_client(**options: Any) -> Newsman:
        # What the command line asks for (--token, --timeout, --no-retry) wins over the
        # configuration; the rest of the application's client options stay.
        try:
            application = state.options()
        except RuntimeError:
            application = {}
        suffix = " ".join(
            part
            for part in (application.get("user_agent_suffix"), options.get("user_agent_suffix"))
            if part
        )

        return Newsman(**{**application, **options, "user_agent_suffix": suffix})

    return Application(env=environment, create_client=create_client, **streams).run(arguments)


@click.command(
    "newsman",
    # Everything after "newsman" belongs to the tool, its own --help and --version too.
    context_settings={"ignore_unknown_options": True, "help_option_names": []},
    short_help='The NewsMAN command line tool. Start with "flask newsman help".',
)
@click.argument("arguments", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
@with_appcontext
def command(context: click.Context, arguments: tuple[str, ...]) -> None:
    """The NewsMAN command line tool, on the account of this application."""
    context.exit(run_tool(list(arguments)))
