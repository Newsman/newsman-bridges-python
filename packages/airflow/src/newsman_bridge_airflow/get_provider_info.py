"""What Airflow reads to learn about this provider.

Airflow finds :func:`get_provider_info` through the ``apache_airflow_provider`` entry point of
the package and calls it when it lists the providers. Nothing heavy is imported here.
"""

from __future__ import annotations

from typing import Any

__all__ = ["get_provider_info"]

#: The connection type, as stored with a connection.
CONNECTION_TYPE = "newsman"
#: The name of the connection type in the connection form.
HOOK_NAME = "NewsMAN"

#: The fields of the connection form that are saved in the "extra" of a connection:
#: name => (label, type, help text).
EXTRA_FIELDS: dict[str, tuple[str, str, str]] = {
    "list_id": (
        "Default list ID",
        "integer",
        "The list a task works on when it names no list.",
    ),
    "endpoint": (
        "API endpoint",
        "string",
        "Leave empty for https://api.newsman.app/v2/.",
    ),
    "timeout": (
        "Timeout (seconds)",
        "integer",
        "How long one API call may take. Leave empty for 30 seconds.",
    ),
}
#: The standard fields NewsMAN has no use for.
HIDDEN_FIELDS = ["host", "schema", "port"]
#: The labels of the standard fields that are kept.
RELABELING = {
    "login": "User ID (optional)",
    "password": "Token: <user id>-<API key>",
}
PLACEHOLDERS = {
    "login": "Only when the next field holds the API key alone",
    "password": "<user id>-<API key>",
}


def get_provider_info() -> dict[str, Any]:
    """The description of the provider: its hook, operators, sensor and connection type."""
    return {
        "package-name": "newsman-bridge-airflow",
        "name": "NewsMAN",
        "description": "`NewsMAN <https://www.newsman.com>`__ email and SMS marketing.\n",
        "integrations": [
            {
                "integration-name": "NewsMAN",
                "external-doc-url": "https://api.newsman.app/docs/en",
                "tags": ["service"],
            }
        ],
        "hooks": [
            {
                "integration-name": "NewsMAN",
                "python-modules": ["newsman_bridge_airflow.hooks"],
            }
        ],
        "operators": [
            {
                "integration-name": "NewsMAN",
                "python-modules": ["newsman_bridge_airflow.operators"],
            }
        ],
        "sensors": [
            {
                "integration-name": "NewsMAN",
                "python-modules": ["newsman_bridge_airflow.sensors"],
            }
        ],
        "connection-types": [
            {
                "hook-class-name": "newsman_bridge_airflow.hooks.NewsmanHook",
                "hook-name": HOOK_NAME,
                "connection-type": CONNECTION_TYPE,
                # Airflow 3.2 and later build the connection form from these two entries.
                # Airflow 3.1 asks the hook (see NewsmanHook).
                "conn-fields": {
                    name: {
                        "label": label,
                        "schema": {"type": [kind, "null"]},
                        "description": description,
                    }
                    for name, (label, kind, description) in EXTRA_FIELDS.items()
                },
                "ui-field-behaviour": {
                    "hidden-fields": list(HIDDEN_FIELDS),
                    "relabeling": dict(RELABELING),
                    "placeholders": dict(PLACEHOLDERS),
                },
            }
        ],
    }
