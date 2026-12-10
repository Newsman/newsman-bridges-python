"""Runs every check of the workspace.

uv run tools/check.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STEPS: list[tuple[str, list[str]]] = [
    ("Coding standard: format", ["uv", "run", "ruff", "format", "--check", "."]),
    ("Coding standard: rules", ["uv", "run", "ruff", "check", "."]),
]

#: The packages outside the uv workspace (the "exclude" list of the root pyproject.toml).
OWN_ENVIRONMENT = {"airflow"}


def main() -> int:
    steps = list(STEPS)
    for package in sorted((ROOT / "packages").iterdir()):
        name = package.name
        # Checked in its own environment (see its README): Airflow has its own virtual
        # environment.
        if name in OWN_ENVIRONMENT or not (package / "pyproject.toml").exists():
            continue
        steps.append((f"Types: {name}", ["uv", "run", "mypy", f"packages/{name}/src"]))
        steps.append((f"Tests: {name}", ["uv", "run", "pytest", f"packages/{name}/tests"]))

    failed: list[str] = []
    for title, command in steps:
        print(f"\n== {title}: {' '.join(command)}", flush=True)
        if subprocess.run(command, cwd=ROOT, check=False).returncode != 0:
            failed.append(title)

    print()
    if failed:
        print("FAILED: " + "; ".join(failed))

        return 1
    print("All checks passed.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
