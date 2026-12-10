"""The signals of the bridge."""

from __future__ import annotations

from django.dispatch import Signal

#: Sent once for every event NewsMAN posts to the webhook view.
#:
#:     @receiver(webhook_received)
#:     def on_newsman_event(sender, event, request, **kwargs):
#:         if event.should_stop_sending:      # unsubscribe, spam complaint, hard bounce
#:             User.objects.filter(email=event.email).update(newsletter=False)
#:
#: ``sender`` is the class ``newsman.webhook.WebhookEvent``; ``event`` is the event; ``request``
#: is the HttpRequest that carried it.
webhook_received = Signal()
