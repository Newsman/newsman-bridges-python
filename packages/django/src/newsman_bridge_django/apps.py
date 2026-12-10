"""The Django application of the bridge: add "newsman_bridge_django" to INSTALLED_APPS."""

from __future__ import annotations

from django.apps import AppConfig


class NewsmanBridgeConfig(AppConfig):
    name = "newsman_bridge_django"
    # Not "newsman": that label stays free for an application of the project itself.
    label = "newsman_sdk"
    verbose_name = "NewsMAN"
