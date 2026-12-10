from __future__ import annotations

import email
import email.policy
from email.message import EmailMessage as MimeMessage
from typing import Any

import django
import pytest
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMessage, EmailMultiAlternatives, send_mail
from django.test import override_settings
from newsman import ApiError, TransportError
from newsman.testing import MockApi

from newsman_bridge_django.mail import EmailBackend

from .conftest import BACKEND

QUEUED = [{"email": "john@example.org", "send_id": "abc", "status": "queued", "reason": None}]
needs_mailers = pytest.mark.skipif(django.VERSION < (6, 1), reason="Django 6.1 brought MAILERS")
before_mailers = pytest.mark.skipif(django.VERSION >= (6, 1), reason="EMAIL_BACKEND only")


def sent(api: MockApi) -> tuple[dict[str, Any], MimeMessage]:
    """The parameters of the last call, and its MIME message read back."""
    request = api.last_request
    assert request is not None
    assert request.operation == "transactional.messageSendRaw"
    parsed = email.message_from_string(request.params["mime_message"], policy=email.policy.default)
    assert isinstance(parsed, MimeMessage)

    return request.params, parsed


def test_send_mail_goes_through_newsman(api: MockApi) -> None:
    api.reply(QUEUED)

    count = send_mail(
        "Your order", "Thank you.", "My Shop <shop@example.org>", ["john@example.org"]
    )

    assert count == 1
    params, message = sent(api)
    assert params["list_id"] == 1000
    assert "account_id" not in params
    assert params["recipients"] == ["john@example.org"]
    assert message["Subject"] == "Your order"
    assert message["From"] == "My Shop <shop@example.org>"
    assert message["To"] == "john@example.org"
    assert message.get_content().strip() == "Thank you."


def test_names_non_ascii_text_html_and_attachments_survive(api: MockApi) -> None:
    api.reply(QUEUED)
    message = EmailMultiAlternatives(
        "Comanda ta ăîșț",
        "Mulțumim, Ștefan.",
        "Magazin <shop@example.org>",
        ["Ștefan Popa <stefan@example.org>"],
        cc=["Ana <ana@example.org>"],
        bcc=["hidden@example.org"],
        reply_to=["help@example.org"],
        headers={"X-Order": "1042"},
    )
    message.attach_alternative("<p>Mulțumim, <b>Ștefan</b>.</p>", "text/html")
    message.attach("invoice.pdf", b"%PDF-1.4 fake", "application/pdf")

    assert message.send() == 1

    params, parsed = sent(api)
    assert params["recipients"] == ["stefan@example.org", "ana@example.org", "hidden@example.org"]
    raw = params["mime_message"]
    assert raw.isascii()
    assert "hidden@example.org" not in raw
    assert parsed["Subject"] == "Comanda ta ăîșț"
    assert parsed["To"] == "Ștefan Popa <stefan@example.org>"
    assert parsed["Cc"] == "Ana <ana@example.org>"
    assert parsed["Reply-To"] == "help@example.org"
    assert parsed["X-Order"] == "1042"
    assert parsed["Bcc"] is None
    text = parsed.get_body(("plain",))
    html = parsed.get_body(("html",))
    assert text is not None
    assert html is not None
    assert text.get_content().strip() == "Mulțumim, Ștefan."
    assert html.get_content().strip() == "<p>Mulțumim, <b>Ștefan</b>.</p>"
    attachments = list(parsed.iter_attachments())
    assert [part.get_filename() for part in attachments] == ["invoice.pdf"]
    assert attachments[0].get_content() == b"%PDF-1.4 fake"


def test_several_messages_are_sent_one_call_each_and_the_answers_are_kept(api: MockApi) -> None:
    api.reply(QUEUED).reply([{**QUEUED[0], "email": "ana@example.org", "send_id": "def"}])
    backend = EmailBackend()
    messages = [
        EmailMessage("One", "1", "shop@example.org", ["john@example.org"]),
        EmailMessage("Nobody", "0", "shop@example.org", []),
        EmailMessage("Two", "2", "shop@example.org", ["ana@example.org"]),
    ]

    assert backend.send_messages(messages) == 2
    assert [request.params["recipients"] for request in api.requests] == [
        ["john@example.org"],
        ["ana@example.org"],
    ]
    assert [results[0]["send_id"] for results in backend.last_results] == ["abc", "def"]


def test_nothing_to_send_makes_no_call(api: MockApi) -> None:
    assert EmailBackend().send_messages([]) == 0
    assert EmailMessage("Nobody", "0", "shop@example.org", []).send() == 0
    assert api.requests == []


def test_an_api_error_is_raised(api: MockApi) -> None:
    api.reply_error(121, "Could not find the SMTP account")

    with pytest.raises(ApiError, match="SMTP account"):
        send_mail("Hello", "Text", "shop@example.org", ["john@example.org"])


def test_fail_silently_swallows_the_errors_of_a_send(api: MockApi) -> None:
    api.reply_error(121, "Could not find the SMTP account").fail().reply(QUEUED)
    backend = EmailBackend(fail_silently=True)
    messages = [
        EmailMessage(subject, "Text", "shop@example.org", ["john@example.org"])
        for subject in ("One", "Two", "Three")
    ]

    assert backend.send_messages(messages) == 1
    assert len(backend.last_results) == 1


def test_a_connection_failure_is_raised(api: MockApi) -> None:
    api.fail(connection_failed=True)
    with override_settings(NEWSMAN={**settings_now(), "MAX_RETRIES": 0}):
        backend = EmailBackend()
        with pytest.raises(TransportError):
            backend.send_messages(
                [EmailMessage("Hello", "Text", "shop@example.org", ["john@example.org"])]
            )


def test_a_project_without_a_list_is_told_so(api: MockApi) -> None:
    setting = {key: value for key, value in settings_now().items() if key != "LIST_ID"}
    with (
        override_settings(NEWSMAN=setting),
        pytest.raises(ImproperlyConfigured, match="LIST_ID"),
    ):
        EmailBackend().send_messages(
            [EmailMessage("Hello", "Text", "shop@example.org", ["john@example.org"])]
        )
    assert api.requests == []


def test_the_list_and_the_account_can_be_given_to_the_backend(api: MockApi) -> None:
    api.reply(QUEUED)
    backend = EmailBackend(list_id=2000, account_id="acc-7")

    backend.send_messages([EmailMessage("Hello", "Text", "shop@example.org", ["john@example.org"])])

    params, _ = sent(api)
    assert params["list_id"] == 2000
    assert params["account_id"] == "acc-7"


def test_the_account_of_the_setting_is_used(api: MockApi) -> None:
    api.reply(QUEUED)
    with override_settings(NEWSMAN={**settings_now(), "ACCOUNT_ID": "acc-1"}):
        send_mail("Hello", "Text", "shop@example.org", ["john@example.org"])

    params, _ = sent(api)
    assert params["account_id"] == "acc-1"


@needs_mailers
def test_a_second_mailer_with_its_own_options(api: MockApi) -> None:
    api.reply(QUEUED)
    mailers = {
        "default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"},
        "newsman": {"BACKEND": BACKEND, "OPTIONS": {"list_id": 3000, "account_id": "acc-3"}},
    }
    with override_settings(MAILERS=mailers):
        message = EmailMessage("Hello", "Text", "shop@example.org", ["john@example.org"])
        assert message.send(using="newsman") == 1
        assert isinstance(mail.mailers["newsman"], EmailBackend)

    params, _ = sent(api)
    assert params["list_id"] == 3000
    assert params["account_id"] == "acc-3"


@needs_mailers
def test_an_unknown_option_of_a_mailer_is_refused_by_django() -> None:
    mailers = {"default": {"BACKEND": BACKEND, "OPTIONS": {"listid": 3000}}}
    with (
        override_settings(MAILERS=mailers),
        pytest.raises(ImproperlyConfigured, match="listid"),
    ):
        mail.mailers.default


@before_mailers
def test_get_connection_gives_the_backend(api: MockApi) -> None:
    api.reply(QUEUED)
    connection = mail.get_connection()

    assert isinstance(connection, EmailBackend)
    assert (
        connection.send_messages(
            [EmailMessage("Hello", "Text", "shop@example.org", ["john@example.org"])]
        )
        == 1
    )


def settings_now() -> dict[str, Any]:
    from django.conf import settings

    return dict(settings.NEWSMAN)
