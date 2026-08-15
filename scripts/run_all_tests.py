from __future__ import annotations

import shutil
import subprocess
import sys

NPM = shutil.which("npm") or "npm"

COMMANDS = [
    [sys.executable, "-m", "pytest", "-m", "not postgres and not performance"],
    [
        sys.executable, "-m", "pytest", "-m", "postgres and not performance",
        "--cov-fail-under=0",
    ],
    [sys.executable, "-m", "pytest", "-m", "performance", "--cov-fail-under=0"],
    [NPM, "run", "test:unit"],
    [NPM, "run", "test:e2e"],
    [sys.executable, "-m", "ruff", "check", "app", "tests", "scripts"],
    [sys.executable, "-m", "mypy", "app"],
]


def main() -> int:
    for command in COMMANDS:
        subprocess.run(command, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
