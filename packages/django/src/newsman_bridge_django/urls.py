"""The URLs of the bridge.

    # urls.py of the project
    urlpatterns = [path("newsman/", include("newsman_bridge_django.urls"))]

gives ``POST /newsman/webhook/<secret>``. The URL to give NewsMAN:
``reverse("newsman:webhook", args=[settings.NEWSMAN["WEBHOOK_SECRET"]])``.
"""

from __future__ import annotations

from django.urls import path

from .views import webhook

app_name = "newsman"

urlpatterns = [
    # No slash at the end: a POST cannot be redirected to the URL with one.
    path("webhook/<str:secret>", webhook, name="webhook"),
]
