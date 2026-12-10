# NewsMAN for Celery

Send data to [NewsMAN](https://www.newsman.com) from your task queue: subscriber imports and
order sync as Celery tasks, and a rate limiter that all your workers share through Redis.

Built on the NewsMAN Python SDK (`newsman-sdk`).

- Python 3.10 or newer
- Celery 5.4 or newer
- Redis only if you use `RedisRateLimiter`

## Install

```bash
pip install newsman-bridge-celery            # the tasks
pip install "newsman-bridge-celery[redis]"   # the tasks and the Redis rate limiter
```

## The tasks

Create `NewsmanTasks` in the module your workers import, next to the Celery application:

```python
import os

from celery import Celery
from newsman_bridge_celery import NewsmanTasks

app = Celery("shop", broker="redis://localhost:6379/0")
newsman = NewsmanTasks(app, token=os.environ["NEWSMAN_API_TOKEN"])
```

The token is the API key of your NewsMAN account, written as `<user id>-<api key>`. It stays
in the worker: it is never put in a task message.

Two tasks are registered:

| Task | Name in Celery | What it does |
|---|---|---|
| `newsman.import_subscribers` | `newsman.import_subscribers` | Imports subscribers into a list |
| `newsman.sync_orders` | `newsman.sync_orders` | Saves orders in NewsMAN remarketing |

### Import subscribers

```python
rows = [
    {"email": "ana@example.com", "firstname": "Ana", "city": "Cluj"},
    {"email": "ion@example.com", "firstname": "Ion"},
]
newsman.import_subscribers.delay(1000, rows, segments=["tag_customers"])
```

- `1000` is the id of the list.
- Each row needs `email`. `firstname`, `lastname` and `phone` are known fields; any other key
  is saved as a property of the subscriber.
- Send one task for every few thousand rows. The message stays small, and a task that fails
  sends again only its own rows.
- The task returns `{"list_id": ..., "import_ids": [...], "count": ...}`. NewsMAN runs an
  import in the background; follow it with the `import.status` operation and the ids.

### Sync orders

```python
from newsman.orders import create_order

order = create_order(
    order_no="100042",
    email="john@example.com",
    firstname="John",
    lastname="Doe",
    total="49.98",
    currency="RON",
    products=[{"id": "23", "quantity": 2, "price": "24.99"}],
)
newsman.sync_orders.delay(1000, [order])
```

`create_order` checks the order and gives back a plain dict, so it travels in a task message
as it is.

Use it for the first load of your order history, or for a nightly catch-up. The task returns
what NewsMAN answered for each order number.

### When something fails

- NewsMAN says the rate limit was reached: the task is put back and tried again after 65
  seconds (NewsMAN refuses the account for 60 seconds), up to 5 times. Change this with
  `rate_limit_delay=` and `max_retries=`.
- An import that stopped after a part of it was already sent is not tried again, because that
  would send the first part twice. The error (`newsman.ImportInterruptedError`) says which
  imports were queued and how many rows went through.
- Any other error fails the task the usual Celery way.

### Options

```python
NewsmanTasks(
    app,
    token="...",  # or client=...
    rate_limit_delay=65.0,
    max_retries=5,
    name_prefix="newsman",  # task names: "<prefix>.import_subscribers", ...
    timeout=30,  # any other option of newsman.Newsman
)
```

- `client=`: a function that returns the `newsman.Newsman` client to use, for a project that
  already has one. With Django and `newsman-bridge-django`:
  `NewsmanTasks(app, client=newsman_bridge_django.get_client)`.
- `name_prefix=`: give a second account its own task names on the same application.
- Each worker process makes its own client at first use.

## A rate limit shared by all workers

NewsMAN limits how many calls an account makes per minute. The SDK can pace the calls so the
limit is never reached, but its built-in limiter counts the calls of one process. Workers are
many processes, often on several machines. `RedisRateLimiter` keeps the count in Redis, where
all of them see it:

```python
import redis
from newsman_bridge_celery import NewsmanTasks, RedisRateLimiter

limiter = RedisRateLimiter(redis.Redis.from_url("redis://localhost:6379/0"))
newsman = NewsmanTasks(app, token="...", rate_limiter=limiter)
```

It works outside Celery too, with any NewsMAN client:

```python
from newsman import AsyncNewsman, Newsman

Newsman(token, rate_limiter=RedisRateLimiter(redis.Redis.from_url(url)))
AsyncNewsman(token, rate_limiter=RedisRateLimiter(redis.asyncio.Redis.from_url(url)))
```

Options:

- `share=0.5`: use only half of every limit, when another system calls the same account.
- `max_wait=120.0`: the longest a call may wait for a free place, in seconds. A longer wait
  raises `newsman.RateLimitError`.
- `key_prefix="newsman:rate:"`: put before the Redis keys. Give each NewsMAN account its own
  prefix when several accounts share one Redis.

The keys expire by themselves.

## Testing your code

Run the tasks in the test process and give them the fake API of the SDK:

```python
from celery import Celery
from newsman.testing import MockApi
from newsman_bridge_celery import NewsmanTasks


def test_orders_are_sent():
    app = Celery("tests", broker="memory://")
    app.conf.update(task_always_eager=True, task_eager_propagates=True)
    api = MockApi().reply({"100042": {"saved": True, "errors": []}})
    newsman = NewsmanTasks(app, token="1-testkey", transport=api)

    newsman.sync_orders.delay(1000, [{"order_no": "100042", ...}])

    assert api.last_request.operation == "remarketing.saveOrders"
```

## License

MIT
