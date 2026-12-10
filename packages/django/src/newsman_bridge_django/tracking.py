"""The NewsMAN Remarketing script of the project.

# A view that reports a purchase:
script = tracking_script(request).purchase({"id": order.number, "revenue": order.total}, [...])
return render(request, "thanks.html", {"newsman_script": script})

{# the template #}
{% load newsman %}
{% newsman_tracking newsman_script %}
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from newsman.tracking import TrackingScript

from .conf import get_setting

__all__ = ["tracking_script"]


def tracking_script(request: HttpRequest | None = None) -> TrackingScript:
    """A tracking script for ``NEWSMAN["REMARKETING_ID"]``.

    :param request: With it, the script element carries the nonce of the page's Content
        Security Policy, when the project has one (Django's own, or django-csp).
    :raises ImproperlyConfigured: When the setting has no remarketing id
    """
    remarketing_id = get_setting("REMARKETING_ID")
    if not remarketing_id:
        raise ImproperlyConfigured(
            'The NEWSMAN setting needs "REMARKETING_ID" for the tracking script: '
            "the id from the NewsMAN account, Settings > Remarketing."
        )
    script = TrackingScript(str(remarketing_id))
    if request is not None:
        nonce = csp_nonce(request)
        if nonce:
            script.nonce(nonce)

    return script


def csp_nonce(request: HttpRequest) -> str:
    """The Content Security Policy nonce of the request; empty when the project has none."""
    try:
        from django.middleware.csp import get_nonce
    except ImportError:  # Django 5.2 has no Content Security Policy of its own.
        nonce = None
    else:
        nonce = get_nonce(request)
    if nonce is None:
        # django-csp
        nonce = getattr(request, "csp_nonce", None)

    return "" if nonce is None else str(nonce)
