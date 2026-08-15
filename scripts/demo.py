"""Create demo data and verify concurrent idempotency against a running service."""

from __future__ import annotations

import json
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE_URL = "http://localhost:8000"


def request_json(path: str, payload: dict[str, object] | None = None) -> dict[str, object]:
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(
        f"{BASE_URL}{path}",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read())
    except HTTPError as exc:
        raise RuntimeError(f"{exc.code}: {exc.read().decode()}") from exc


def customer_payload(event_id: str, ticket_id: str, direction: str, age: int) -> dict[str, object]:
    return {
        "external_id": event_id,
        "event_type": "customer_message",
        "ticket_id": ticket_id,
        "occurred_at": (datetime.now(UTC) - timedelta(seconds=age)).isoformat(),
        "customer_id": f"demo-{direction}",
        "channel": "demo-chat",
        "direction": direction,
        "text": "Демонстрационное обращение для проверки SLA",
    }


def main() -> int:
    print("health:", request_json("/health"))
    suffix = uuid.uuid4().hex[:8]
    duplicate_event = f"demo-concurrent-{suffix}"
    duplicate_ticket = f"demo-ticket-{suffix}"
    payload = customer_payload(duplicate_event, duplicate_ticket, "concurrency", 10)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: request_json("/api/events", payload), range(20)))
    outcomes = [result["outcome"] for result in results]
    assert outcomes.count("created") == 1, outcomes
    assert outcomes.count("duplicate") == 19, outcomes

    query = urlencode({"direction": "concurrency", "limit": 500})
    tickets = request_json(f"/api/tickets?{query}")
    matching = [item for item in tickets["items"] if item["external_id"] == duplicate_ticket]
    assert len(matching) == 1, matching

    for index, (direction, age) in enumerate((("sales", 30), ("support", 90), ("billing", 210))):
        request_json(
            "/api/events",
            customer_payload(
                f"demo-{suffix}-{index}", f"demo-{suffix}-ticket-{index}", direction, age
            ),
        )

    print("idempotency: one created, nineteen duplicates, one open ticket")
    print("metrics:", request_json("/api/metrics"))
    print(f"dashboard: {BASE_URL}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
