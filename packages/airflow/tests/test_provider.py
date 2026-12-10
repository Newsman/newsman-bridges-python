from __future__ import annotations

import json
import subprocess
import sys
from importlib import metadata, resources
from typing import Any

import jsonschema

import newsman_bridge_airflow
from newsman_bridge_airflow.get_provider_info import get_provider_info


def test_the_package_tells_airflow_where_its_provider_information_is() -> None:
    (entry,) = metadata.entry_points(group="apache_airflow_provider", name="provider_info").select(
        value="newsman_bridge_airflow.get_provider_info:get_provider_info"
    )

    assert entry.load()()["package-name"] == "newsman-bridge-airflow"
    assert metadata.version("newsman-bridge-airflow") == newsman_bridge_airflow.__version__


def test_the_provider_information_is_what_airflow_accepts() -> None:
    schema = json.loads(
        resources.files("airflow").joinpath("provider_info.schema.json").read_text("utf-8")
    )

    jsonschema.validate(get_provider_info(), schema)


def test_every_module_and_class_the_provider_names_exists() -> None:
    info = get_provider_info()
    modules = [
        module
        for kind in ("hooks", "operators", "sensors")
        for entry in info[kind]
        for module in entry["python-modules"]
    ]

    for module in modules:
        __import__(module)
    (connection_type,) = info["connection-types"]
    module, _, name = connection_type["hook-class-name"].rpartition(".")
    hook: Any = getattr(sys.modules[module], name)
    assert hook is newsman_bridge_airflow.NewsmanHook
    assert hook.conn_type == connection_type["connection-type"] == "newsman"
    assert hook.hook_name == connection_type["hook-name"] == "NewsMAN"


def _hooks() -> Any:
    """Connection type => hook, from where the installed Airflow keeps them."""
    try:
        from airflow.sdk.providers_manager_runtime import ProvidersManagerTaskRuntime
    except ImportError:  # Before Airflow 3.2
        from airflow.providers_manager import ProvidersManager

        return ProvidersManager().hooks

    return ProvidersManagerTaskRuntime().hooks


def test_airflow_lists_the_provider_and_its_connection_type() -> None:
    from airflow.providers_manager import ProvidersManager

    manager = ProvidersManager()

    assert "newsman-bridge-airflow" in manager.providers
    assert manager.providers["newsman-bridge-airflow"].version == newsman_bridge_airflow.__version__
    hook = _hooks()["newsman"]
    assert hook is not None
    assert hook.hook_class_name == "newsman_bridge_airflow.hooks.NewsmanHook"
    assert hook.connection_id_attribute_name == "newsman_conn_id"
    assert hook.hook_name == "NewsMAN"
    assert hook.connection_testable


def test_the_connection_form_shows_only_the_fields_newsman_uses() -> None:
    # Asked in a process of its own, the way the API server of Airflow asks: Airflow reads the
    # forms of all providers once per process.
    code = (
        "import json\n"
        "from airflow.api_fastapi.core_api.services.ui.connections import HookMetaService\n"
        "forms = HookMetaService.hook_meta_data()\n"
        "(form,) = [form for form in forms if form.connection_type == 'newsman']\n"
        "print('FORM=' + json.dumps(form.model_dump(mode='json')))\n"
    )

    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)

    assert done.returncode == 0, done.stderr
    assert "newsman" not in done.stderr.lower(), done.stderr
    (line,) = [line for line in done.stdout.splitlines() if line.startswith("FORM=")]
    form = json.loads(line.removeprefix("FORM="))
    assert form["hook_name"] == "NewsMAN"
    standard = form["standard_fields"]
    assert standard["host"]["hidden"]
    assert standard["port"]["hidden"]
    assert standard["url_schema"]["hidden"]
    assert not standard["login"]["hidden"]
    assert standard["login"]["title"] == "User ID (optional)"
    assert not standard["password"]["hidden"]
    assert standard["password"]["title"] == "Token: <user id>-<API key>"
    assert standard["password"]["placeholder"] == "<user id>-<API key>"
    extra = form["extra_fields"]
    assert list(extra) == ["list_id", "endpoint", "timeout"]
    assert extra["list_id"]["schema"]["title"] == "Default list ID"
    assert extra["list_id"]["schema"]["type"] == ["integer", "null"]
    assert extra["list_id"]["description"] == "The list a task works on when it names no list."
    assert extra["endpoint"]["schema"]["type"] == ["string", "null"]
    assert extra["timeout"]["schema"]["title"] == "Timeout (seconds)"


def test_listing_the_providers_loads_neither_airflow_nor_the_sdk() -> None:
    code = (
        "import sys\n"
        "from newsman_bridge_airflow.get_provider_info import get_provider_info\n"
        "get_provider_info()\n"
        "loaded = [name for name in ('airflow', 'newsman') if name in sys.modules]\n"
        "sys.exit(', '.join(loaded) or 0)\n"
    )

    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)

    assert done.returncode == 0, done.stderr
