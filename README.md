# NewsMAN bridges for Python

Small packages that connect the NewsMAN Python SDK (`newsman-sdk`) to the frameworks and
platforms of the Python world. One repository, one package per bridge (`packages/*`).

| Package | For |
| --- | --- |
| [`newsman-bridge-django`](packages/django) | Django (with django-oscar and Wagtail) |
| [`newsman-bridge-flask`](packages/flask) | Flask |
| [`newsman-bridge-fastapi`](packages/fastapi) | FastAPI and Starlette |
| [`newsman-bridge-celery`](packages/celery) | Celery |
| [`newsman-bridge-saleor`](packages/saleor) | Saleor |
| [`newsman-bridge-airflow`](packages/airflow) | Apache Airflow |
| [`newsman-bridge-litestar`](packages/litestar) | Litestar |

Odoo and Frappe have repositories of their own, as their platforms install them:
[newsman-bridge-odoo](https://github.com/Newsman/newsman-bridge-odoo) (Odoo 18, 19 and 20) and
[newsman-bridge-frappe](https://github.com/Newsman/newsman-bridge-frappe) (Frappe / ERPNext 16).

Pyramid, Tornado, aiohttp and Sanic need no package: the webhook helpers of the
[SDK](https://github.com/Newsman/newsman-sdk-python) are enough.

Every package is on PyPI: `pip install newsman-bridge-<name>`, for example
`pip install newsman-bridge-django`. It installs the SDK with it.

## Working here

```sh
# The SDK is taken from the folder beside this one, so a change to both can be tried together.
git clone https://github.com/Newsman/newsman-sdk-python ../newsman-sdk-python
uv sync --all-packages     # one environment with every bridge of the workspace
uv run tools/check.py      # formatting, linter, types, tests
```
