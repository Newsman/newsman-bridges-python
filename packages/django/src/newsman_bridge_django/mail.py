"""Sends the project's email through the NewsMAN transactional API.

Django 6.1 and above (the ``MAILERS`` setting)::

    MAILERS = {
        "default": {
            "BACKEND": "newsman_bridge_django.mail.EmailBackend",
            # "OPTIONS": {"list_id": 1000, "account_id": "..."},   # default: the NEWSMAN setting
        },
    }

Django 5.2 and 6.0::

    EMAIL_BACKEND = "newsman_bridge_django.mail.EmailBackend"

Everything Django sends then goes through NewsMAN: ``send_mail()``, ``EmailMessage``,
``EmailMultiAlternatives`` with its attachments and headers, the password reset email, the
error emails to the admins.
"""

from __future__ import annotations

from collections.abc import Sequence
from email import message_from_bytes
from email.message import EmailMessage as MimeMessage
from email.policy import default as default_policy
from email.utils import getaddresses
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.message import EmailMessage
from newsman import Newsman, NewsmanError
from newsman.email import TransactionalMailer

from . import get_client
from .conf import get_settings

__all__ = ["EmailBackend"]


class EmailBackend(BaseEmailBackend):
    """The email backend.

    :param fail_silently: Swallow the errors of a send (the message then counts as not sent)
    :param list_id: The list the email is sent through; default ``NEWSMAN["LIST_ID"]``
    :param account_id: The SMTP account, when the list has several; default
        ``NEWSMAN["ACCOUNT_ID"]``
    :param client: The client the calls are made with; default the one of the project
    """

    def __init__(
        self,
        fail_silently: bool = False,
        *,
        list_id: int | str | None = None,
        account_id: str | None = None,
        client: Newsman | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.fail_silently = fail_silently
        self._list_id = list_id
        self._account_id = account_id
        self._client = client
        #: What NewsMAN answered for the messages of the last send_messages() call: one list
        #: of results (one per recipient, with its "send_id") per message sent.
        self.last_results: list[list[dict[str, Any]]] = []

    def _mailer(self) -> TransactionalMailer:
        conf = get_settings()
        list_id = self._list_id if self._list_id is not None else conf["LIST_ID"]
        if list_id is None or list_id == "":
            raise ImproperlyConfigured(
                'Sending email through NewsMAN needs a list: set "LIST_ID" in the NEWSMAN '
                'setting, or "list_id" in the OPTIONS of the mailer.'
            )
        account_id = self._account_id if self._account_id is not None else conf["ACCOUNT_ID"]

        return TransactionalMailer(
            self._client or get_client(),
            list_id=list_id,
            account_id=str(account_id) if account_id else None,
        )

    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        """Sends the messages; returns how many NewsMAN took."""
        self.last_results = []
        if not email_messages:
            return 0
        mailer = self._mailer()
        sent = 0
        for email_message in email_messages:
            # "Name <address>" entries, as plain addresses, each once.
            recipients = list(
                dict.fromkeys(
                    address
                    for _name, address in getaddresses(
                        [str(entry) for entry in email_message.recipients()]
                    )
                    if address
                )
            )
            if not recipients:
                continue
            mime: Any = email_message.message()
            if not isinstance(mime, MimeMessage):
                # Django 5.2 builds the message with classes of its own, which cannot be
                # written the way mail servers take it (non-ASCII text encoded): read it into
                # Python's current class first.
                mime = message_from_bytes(mime.as_bytes(linesep="\r\n"), policy=default_policy)
            try:
                results = mailer.send_message(mime, recipients=recipients)
            except NewsmanError:
                if not self.fail_silently:
                    raise
                continue
            self.last_results.append([dict(result) for result in results])
            sent += 1

        return sent
