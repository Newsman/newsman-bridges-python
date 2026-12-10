"""The webhook view: NewsMAN posts the events of a list to it."""

from __future__ import annotations

from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from newsman import InvalidArgumentError
from newsman.webhook import (
    WebhookEvent,
    is_webhook_secret_valid,
    webhook_events_from_body,
    webhook_events_from_form,
)

from .conf import get_setting
from .signals import webhook_received

__all__ = ["webhook"]


@csrf_exempt
@require_POST
def webhook(request: HttpRequest, secret: str) -> JsonResponse:
    """Sends the signal ``webhook_received`` for every event of the call.

    NewsMAN does not sign its calls: the secret in the URL is what proves where they come from.
    Without ``NEWSMAN["WEBHOOK_SECRET"]`` the view answers 404 to everything.
    """
    expected = get_setting("WEBHOOK_SECRET")
    if not is_webhook_secret_valid(expected if isinstance(expected, str) else "", secret):
        return JsonResponse({"error": "Not found"}, status=404)
    try:
        if request.content_type == "application/json":
            # Not what NewsMAN sends, but read for who forwards the events that way.
            events = webhook_events_from_body(request.body, request.content_type)
        else:
            # A form, the way NewsMAN posts it (Django reads the multipart kind too).
            events = webhook_events_from_form(request.POST)
    except InvalidArgumentError:
        return JsonResponse({"error": "The events cannot be read"}, status=400)
    for event in events:
        webhook_received.send(sender=WebhookEvent, event=event, request=request)

    return JsonResponse({"received": len(events)})
