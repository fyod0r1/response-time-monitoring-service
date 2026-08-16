from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid


def run(*args: str, check: bool = True, env: dict[str, str] | None = None) -> None:
    subprocess.run(args, check=check, env=env)


def wait_for_health(url: str, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(1)
    raise TimeoutError(f"E2E API did not become healthy within {timeout:g}s")


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def main() -> int:
    project = f"response-pulse-e2e-{uuid.uuid4().hex[:8]}"
    api_port = find_free_port()
    base_url = f"http://127.0.0.1:{api_port}"
    compose = ("docker", "compose", "-p", project)
    environment = os.environ.copy()
    environment.update({
        "WARNING_THRESHOLD_SECONDS": "60",
        "OVERDUE_THRESHOLD_SECONDS": "180",
        "SLA_SCAN_INTERVAL_SECONDS": "1",
        "OUTBOX_POLL_INTERVAL_SECONDS": "0.2",
        "API_PORT": str(api_port),
        "E2E_BASE_URL": base_url,
    })
    try:
        run(*compose, "up", "--build", "--detach", "--wait", env=environment)
        wait_for_health(f"{base_url}/health")
        npx = shutil.which("npx")
        if npx is None:
            raise RuntimeError("npx is required for Playwright E2E tests")
        run(npx, "playwright", "test", env=environment)
        return 0
    finally:
        run(*compose, "down", "--volumes", "--remove-orphans", check=False, env=environment)


if __name__ == "__main__":
    sys.exit(main())
