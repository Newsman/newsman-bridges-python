# NewsMAN for Apache Airflow

Use [NewsMAN](https://www.newsman.com) in your Airflow DAGs: import subscribers, wait for the
imports, sync the orders of a shop, or call any other operation of the NewsMAN API.

The package is an Airflow provider. It adds:

- a connection type, **NewsMAN**, for the account;
- a hook, `NewsmanHook`;
- three operators: `NewsmanImportSubscribersOperator`, `NewsmanSyncOrdersOperator` and
  `NewsmanCallOperator`;
- a sensor, `NewsmanImportSensor`.

Built on the NewsMAN Python SDK (`newsman-sdk`).

- Apache Airflow 3.1 or newer (tested with 3.1, 3.2, 3.3 and 3.4)
- Python 3.10 or newer (Airflow 3.4 itself needs Python 3.11)

## Install

Install it where Airflow is installed: the scheduler, the DAG processor, the API server and
the workers.

```bash
pip install newsman-bridge-airflow
```

Airflow finds the provider by itself. To check:

```bash
airflow providers list | grep newsman
airflow providers hooks | grep newsman
```

## The connection

Create a connection of the type **NewsMAN** (Admin > Connections). The default connection id
is `newsman_default`; every task uses it unless you give `newsman_conn_id=`.

| Field | What to put in it |
|---|---|
| Token | The token of your NewsMAN account, written as `<user id>-<API key>` |
| User ID (optional) | Only if you prefer to keep the two apart: the user id here, and only the API key in the token field |
| Default list ID | The list a task works on when it names no list |
| API endpoint | Leave empty |
| Timeout (seconds) | How long one API call may take. Leave empty for 30 seconds |

The same connection from the command line:

```bash
airflow connections add newsman_default \
    --conn-type newsman \
    --conn-password '<user id>-<API key>' \
    --conn-extra '{"list_id": 1000}'
```

Or as an environment variable:

```bash
export AIRFLOW_CONN_NEWSMAN_DEFAULT='{"conn_type": "newsman", "password": "<user id>-<API key>", "extra": {"list_id": 1000}}'
```

In the JSON, the token is `password`, the user id is `login`, and the other three fields are
`list_id`, `endpoint` and `timeout` inside `extra`.

The **Test** button of the connection form reads the lists of the account. Airflow keeps that
button switched off until you set `[core] test_connection = Enabled`.

The token stays in the connection. It is never an argument of a task, so it is not in the
rendered templates or in XCom, and the package never writes it to a log.

## Import subscribers

```python
from newsman_bridge_airflow import NewsmanImportSubscribersOperator

import_customers = NewsmanImportSubscribersOperator(
    task_id="import_customers",
    list_id=1000,
    subscribers=[
        {"email": "ana@example.com", "firstname": "Ana", "city": "Cluj"},
        {"email": "ion@example.com", "firstname": "Ion"},
    ],
    segments=["tag_customers"],
)
```

- `subscribers`: one dict per subscriber. Each needs `email`. `firstname` and `lastname` are
  known fields; any other key is saved as a property of the subscriber.
- `list_id`: leave it out to use the default list of the connection.
- `segments`: segment ids to add the subscribers to. A tag is written `tag_<name>`.
- `delay_seconds`: start the import later.

`list_id`, `subscribers` and `segments` are templated. Each can be a value, the output of
another task (`other_task.output`) or a template. A template must give JSON, for example
`"{{ ti.xcom_pull(task_ids='read_customers') | tojson }}"`.

NewsMAN imports in the background. The task ends when the subscribers are handed over, and
returns the ids of the imports (a list of texts) as its XCom value. Many rows are sent in
several calls, so there can be more than one id.

## Wait for the imports

```python
from newsman_bridge_airflow import NewsmanImportSensor

wait_for_import = NewsmanImportSensor(
    task_id="wait_for_import",
    import_ids=import_customers.output,
    mode="reschedule",
    poke_interval=60,
    timeout=3600,
)
```

The sensor asks NewsMAN for the state of each import until all are finished. With
`mode="reschedule"` the worker is free between two questions; the default `mode="poke"` works
too. It returns, as its XCom value, what NewsMAN reported for each import id, with the
counters (new, updated, invalid, ...).

The task fails when NewsMAN reports that an import ended in an error.

## Sync orders

```python
from newsman.orders import create_order
from newsman_bridge_airflow import NewsmanSyncOrdersOperator

order = create_order(
    order_no="100042",
    email="john@example.com",
    firstname="John",
    lastname="Doe",
    total="49.98",
    currency="RON",
    products=[{"id": "23", "quantity": 2, "price": "24.99"}],
)

sync_orders = NewsmanSyncOrdersOperator(task_id="sync_orders", list_id=1000, orders=[order])
```

`create_order` checks the order and gives back a plain dict. `orders` and `list_id` are
templated, like the fields of the import.

Use it for the first load of your order history, or for a nightly catch-up. The task returns
what NewsMAN answered for each order number: `{"100042": {"saved": True, "errors": []}}`. An
order NewsMAN did not save is written to the task log as a warning, and the task does not
fail for it: NewsMAN would refuse that order again on a retry. Give `fail_on_refused=True` to
be alerted instead: the task then fails after every order was sent, and is not tried again.

## Call any API operation

```python
from newsman_bridge_airflow import NewsmanCallOperator

count_subscribers = NewsmanCallOperator(
    task_id="count_subscribers",
    operation="list.count",
    parameters={"list_id": 1000},
)
```

`operation` is the id of the operation, with the names of the NewsMAN API. `parameters` is a
dict of parameter name and value. Both are templated. The task returns what NewsMAN answered;
set `do_xcom_push=False` when the answer is large or you do not need it.

The argument is called `parameters` because every Airflow task already has `params`, which
means something else.

## A whole DAG

```python
from datetime import datetime, timedelta

from airflow.sdk import DAG
from newsman.orders import create_order
from newsman_bridge_airflow import (
    NewsmanImportSensor,
    NewsmanImportSubscribersOperator,
    NewsmanSyncOrdersOperator,
)

with DAG(
    dag_id="newsman_nightly",
    schedule="@daily",
    start_date=datetime(2026, 1, 1),
    default_args={"retries": 3, "retry_delay": timedelta(minutes=2)},
):
    import_customers = NewsmanImportSubscribersOperator(
        task_id="import_customers",
        subscribers=[{"email": "ana@example.com", "firstname": "Ana"}],
        segments=["tag_customers"],
    )
    wait_for_import = NewsmanImportSensor(
        task_id="wait_for_import",
        import_ids=import_customers.output,
        mode="reschedule",
        poke_interval=60,
        timeout=3600,
    )
    sync_orders = NewsmanSyncOrdersOperator(
        task_id="sync_orders",
        orders=[
            create_order(
                order_no="100042",
                email="ana@example.com",
                total="49.98",
                currency="RON",
                products=[{"id": "23", "quantity": 2, "price": "24.99"}],
            )
        ],
    )

    wait_for_import >> sync_orders
```

No task names a list here: all three use the default list of the connection.

## The hook, in your own tasks

For anything the operators do not cover, use the hook inside a task:

```python
from airflow.sdk import task
from newsman_bridge_airflow import NewsmanHook


@task
def import_all_customers() -> list[str]:
    hook = NewsmanHook()  # or NewsmanHook("my_connection_id")
    rows = ({"email": email, "firstname": name} for email, name in read_customers())

    return hook.import_subscribers(rows, segments=["tag_customers"])
```

This is the way to import many rows: they are read one at a time from your generator or
database cursor and never pass through XCom.

| Method | What it does |
|---|---|
| `hook.call(operation, params)` | Calls one API operation |
| `hook.import_subscribers(rows, list_id=None, segments=None, delay_seconds=0)` | Imports subscribers, returns the import ids |
| `hook.import_statuses(import_ids)` | Asks once for the state of each import |
| `hook.sync_orders(orders, list_id=None)` | Saves orders |
| `hook.get_conn()` | The `newsman.Newsman` client itself |
| `hook.list_id` | The default list of the connection |

`NewsmanHook(client_options={...})` passes any other option of `newsman.Newsman` to the
client, for example `{"wait_on_rate_limit": True}`.

## When something fails

- **NewsMAN says the rate limit was reached.** The task fails in the ordinary way, so Airflow
  tries it again if the task has retries left. NewsMAN refuses the account for 60 seconds:
  give your tasks `retries` and a `retry_delay` of more than a minute, as in the DAG above. A
  sensor does not fail: it asks again at its next poke.
- **Errors a second try cannot repair** fail the task at once, whatever its `retries`: a wrong
  or missing token, a key that may not call the operation, an unknown operation, a missing
  parameter, data that cannot be sent (a subscriber without an email, subscribers that are not
  a list), no list named anywhere.
- **An import that stopped after a part of it was already sent** also fails at once, because
  a second try would send the first part again. The error says which imports NewsMAN already
  queued and how many rows went through.
- **Any other error** (NewsMAN cannot be reached, an internal error of NewsMAN) fails the task
  the usual way, and Airflow tries again if the task has retries left.

## Testing your DAG code

Give the hook the fake API of the SDK, then run a task yourself. Nothing leaves the machine
and no Airflow has to run.

```python
import os

os.environ["AIRFLOW__CORE__UNIT_TEST_MODE"] = "True"  # before Airflow is imported

from newsman.testing import MockApi
from newsman_bridge_airflow import NewsmanHook, NewsmanSyncOrdersOperator


def test_orders_are_sent(monkeypatch):
    api = MockApi().reply({"100042": {"saved": True, "errors": []}})
    monkeypatch.setattr(NewsmanHook, "get_conn", lambda self: api.client())
    task = NewsmanSyncOrdersOperator(
        task_id="sync_orders", list_id=1000, orders=[{"order_no": "100042"}]
    )

    result = task.execute({})

    assert result == {"100042": {"saved": True, "errors": []}}
    assert api.last_request.operation == "remarketing.saveOrders"
```

## License

MIT
