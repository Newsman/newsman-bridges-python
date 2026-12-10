"""``python manage.py newsman ...``: the NewsMAN command line tool, on the account of the project.

    python manage.py newsman doctor
    python manage.py newsman lists
    python manage.py newsman describe subscriber.saveSubscribe
    python manage.py newsman help

It is the ``newsman`` tool of the SDK. The token comes from the ``NEWSMAN`` setting, and so do
the other client options of the project (endpoint, timeout, rate limiter, ...).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError, CommandParser
from newsman import Newsman
from newsman.cli import TOKEN_SOURCE, Application, TextSink

from ... import client_options
from ...conf import get_settings


class _Plain:
    """Writes text as it comes: Django's own output adds a line end to every write."""

    def __init__(self, wrapped: Any) -> None:
        self._wrapped = wrapped

    def write(self, text: str, /) -> object:
        return self._wrapped.write(text, ending="")


def run_tool(
    arguments: list[str], *, stdout: TextSink | None = None, stderr: TextSink | None = None
) -> int:
    """Runs the NewsMAN tool with the account of the project; returns its exit code."""
    environment = dict(os.environ)
    conf = get_settings()
    token = conf["TOKEN"]
    if not token and conf["USER_ID"] and conf["API_KEY"]:
        token = f"{conf['USER_ID']}-{conf['API_KEY']}"
    if token:
        environment["NEWSMAN_API_TOKEN"] = str(token)
        environment[TOKEN_SOURCE] = "the NEWSMAN setting of the Django project"
    if conf["ENDPOINT"]:
        environment["NEWSMAN_API_ENDPOINT"] = str(conf["ENDPOINT"])

    def create_client(**options: Any) -> Newsman:
        # What the command line asks for (--token, --timeout, --no-retry) wins over the
        # settings; the rest of the project's client options stay.
        try:
            project = client_options()
        except ImproperlyConfigured:
            project = {}
        suffix = " ".join(
            part
            for part in (project.get("user_agent_suffix"), options.get("user_agent_suffix"))
            if part
        )

        return Newsman(**{**project, **options, "user_agent_suffix": suffix})

    return Application(
        env=environment, stdout=stdout, stderr=stderr, create_client=create_client
    ).run(arguments)


class Command(BaseCommand):
    help = (
        "The NewsMAN command line tool, on the account of the NEWSMAN setting. "
        'Start with "manage.py newsman help" or "manage.py newsman doctor".'
    )
    # The tool needs no database and no system checks.
    requires_system_checks: Any = []  # noqa: RUF012 - the name and shape Django asks for

    def run_from_argv(self, argv: list[str]) -> None:
        # Everything after "newsman" belongs to the tool, its own --help and --version too.
        code = run_tool(argv[2:])
        if code:
            sys.exit(code)

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "arguments",
            nargs=argparse.REMAINDER,
            help='What to hand to the tool, for example: lists --json. See "newsman help".',
        )

    def handle(self, *args: Any, **options: Any) -> None:
        # The way in for call_command("newsman", "lists", "--json").
        code = run_tool(
            list(options["arguments"]), stdout=_Plain(self.stdout), stderr=_Plain(self.stderr)
        )
        if code:
            raise CommandError(
                f"The NewsMAN tool ended with the exit code {code}.", returncode=code
            )
