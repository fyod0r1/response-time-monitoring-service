"""Seed presentation data and optionally simulate a live stream of CRM events."""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "http://localhost:8000"
DIRECTIONS = ("sales", "support", "billing")
CHANNELS = ("crm-chat", "web-chat", "email")
MESSAGES = (
    "Подскажите статус заказа",
    "Нужна помощь с оплатой",
    "Не получается войти в личный кабинет",
    "Хочу уточнить условия подключения",
    "Когда со мной свяжется специалист?",
)
RESPONSE_DELAYS = (15, 45, 90, 210)

JsonObject = dict[str, Any]
Requester = Callable[[str, JsonObject | None], JsonObject]


def request_json(
    path: str,
    payload: JsonObject | None = None,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> JsonObject:
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(
        f"{base_url.rstrip('/')}{path}",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read())
    except HTTPError as exc:
        raise RuntimeError(f"{exc.code}: {exc.read().decode()}") from exc


def customer_payload(
    event_id: str,
    ticket_id: str,
    direction: str,
    occurred_at: datetime,
    *,
    customer_id: str | None = None,
    channel: str = "demo-chat",
    text: str = "Демонстрационное обращение для проверки SLA",
) -> JsonObject:
    return {
        "external_id": event_id,
        "event_type": "customer_message",
        "ticket_id": ticket_id,
        "occurred_at": occurred_at.isoformat(),
        "customer_id": customer_id or f"demo-{direction}",
        "channel": channel,
        "direction": direction,
        "text": text,
    }


def employee_payload(
    event_id: str,
    ticket_id: str,
    occurred_at: datetime,
    *,
    employee_id: str = "demo-employee",
) -> JsonObject:
    return {
        "external_id": event_id,
        "event_type": "employee_response",
        "ticket_id": ticket_id,
        "occurred_at": occurred_at.isoformat(),
        "employee_id": employee_id,
    }


@dataclass(frozen=True)
class PendingResponse:
    ticket_id: str
    event_id: str
    answer_at: datetime
    employee_id: str


class LiveSimulator:
    """Generate new tickets and close a configurable share after realistic delays."""

    def __init__(
        self,
        request: Requester,
        *,
        random_source: random.Random,
        answer_rate: float,
    ) -> None:
        self.request = request
        self.random = random_source
        self.answer_rate = answer_rate
        self.pending_responses: list[PendingResponse] = []
        self.created = 0
        self.answered = 0

    def tick(self, now: datetime) -> tuple[int, int]:
        answered = self._send_due_responses(now)
        self._create_ticket(now)
        return 1, answered

    def _create_ticket(self, now: datetime) -> None:
        token = uuid.uuid4().hex[:10]
        direction = self.random.choice(DIRECTIONS)
        ticket_id = f"live-ticket-{token}"
        self.request(
            "/api/events",
            customer_payload(
                f"live-customer-{token}",
                ticket_id,
                direction,
                now,
                customer_id=f"customer-{self.random.randint(1000, 9999)}",
                channel=self.random.choice(CHANNELS),
                text=self.random.choice(MESSAGES),
            ),
        )
        self.created += 1

        if self.random.random() <= self.answer_rate:
            delay = self.random.choice(RESPONSE_DELAYS)
            self.pending_responses.append(
                PendingResponse(
                    ticket_id=ticket_id,
                    event_id=f"live-response-{token}",
                    answer_at=now + timedelta(seconds=delay),
                    employee_id=f"employee-{self.random.randint(1, 12)}",
                )
            )

    def _send_due_responses(self, now: datetime) -> int:
        due = [response for response in self.pending_responses if response.answer_at <= now]
        self.pending_responses = [
            response for response in self.pending_responses if response.answer_at > now
        ]
        for response in due:
            self.request(
                "/api/events",
                employee_payload(
                    response.event_id,
                    response.ticket_id,
                    response.answer_at,
                    employee_id=response.employee_id,
                ),
            )
        self.answered += len(due)
        return len(due)


def seed_presentation_data(request: Requester, *, now: datetime) -> str:
    """Create deterministic SLA examples, answered tickets, and verify idempotency."""
    suffix = uuid.uuid4().hex[:8]
    duplicate_event = f"demo-concurrent-{suffix}"
    duplicate_ticket = f"demo-ticket-{suffix}"
    duplicate = customer_payload(
        duplicate_event,
        duplicate_ticket,
        "concurrency",
        now - timedelta(seconds=10),
    )

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: request("/api/events", duplicate), range(20)))
    outcomes = [result["outcome"] for result in results]
    assert outcomes.count("created") == 1, outcomes
    assert outcomes.count("duplicate") == 19, outcomes

    query = urlencode({"direction": "concurrency", "limit": 500})
    tickets = request(f"/api/tickets?{query}", None)
    matching = [
        item for item in tickets["items"] if item["source_ticket_id"] == duplicate_ticket
    ]
    assert len(matching) == 1, matching

    for index, (direction, age) in enumerate(
        (("sales", 30), ("support", 90), ("billing", 210))
    ):
        request(
            "/api/events",
            customer_payload(
                f"demo-open-{suffix}-{index}",
                f"demo-open-{suffix}-ticket-{index}",
                direction,
                now - timedelta(seconds=age),
            ),
        )

    for index, response_seconds in enumerate((15, 75, 220)):
        opened_at = now - timedelta(seconds=response_seconds + 10)
        ticket_id = f"demo-answered-{suffix}-ticket-{index}"
        request(
            "/api/events",
            customer_payload(
                f"demo-answered-{suffix}-{index}",
                ticket_id,
                DIRECTIONS[index],
                opened_at,
                text="Обращение с первым ответом для демонстрации метрик",
            ),
        )
        result = request(
            "/api/events",
            employee_payload(
                f"demo-response-{suffix}-{index}",
                ticket_id,
                opened_at + timedelta(seconds=response_seconds),
                employee_id=f"demo-employee-{index + 1}",
            ),
        )
        assert result["outcome"] == "closed", result

    return suffix


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create presentation data and optionally emulate a live CRM stream."
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Service base URL")
    parser.add_argument(
        "--interval",
        type=float,
        help="Run continuously and create one ticket every N seconds",
    )
    parser.add_argument(
        "--answer-rate",
        type=float,
        default=0.75,
        help="Share of live tickets that eventually receive an answer (default: 0.75)",
    )
    parser.add_argument("--random-seed", type=int, help="Seed for reproducible live traffic")
    parser.add_argument(
        "--max-ticks",
        type=int,
        help="Stop after N live ticks (default: run until Ctrl+C)",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=3,
        help="Wait for the SLA worker before printing metrics (default: 3)",
    )
    parser.add_argument(
        "--skip-initial",
        action="store_true",
        help="Start live traffic without creating the presentation dataset",
    )
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.interval is not None and args.interval <= 0:
        parser.error("--interval must be greater than zero")
    if not 0 <= args.answer_rate <= 1:
        parser.error("--answer-rate must be between 0 and 1")
    if args.settle_seconds < 0:
        parser.error("--settle-seconds cannot be negative")
    if args.max_ticks is not None and args.max_ticks <= 0:
        parser.error("--max-ticks must be greater than zero")
    if args.max_ticks is not None and args.interval is None:
        parser.error("--max-ticks requires --interval")
    if args.skip_initial and args.interval is None:
        parser.error("--skip-initial requires --interval")


def run(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_args(parser, args)
    def request(path: str, payload: JsonObject | None = None) -> JsonObject:
        return request_json(path, payload, base_url=args.base_url)

    print("health:", request("/health", None))
    if not args.skip_initial:
        suffix = seed_presentation_data(request, now=datetime.now(UTC))
        print(f"initial dataset: {suffix}")
        print("idempotency: one created, nineteen duplicates, one open ticket")
        print("answered examples: 15s, 75s, 220s (median: 75s)")
        if args.settle_seconds:
            time.sleep(args.settle_seconds)
        print("metrics:", request("/api/metrics", None))

    print(f"dashboard: {args.base_url.rstrip('/')}/")
    if args.interval is None:
        return 0

    simulator = LiveSimulator(
        request,
        random_source=random.Random(args.random_seed),
        answer_rate=args.answer_rate,
    )
    print(
        f"live simulation: one ticket every {args.interval:g}s, "
        f"answer rate {args.answer_rate:.0%}; press Ctrl+C to stop"
    )
    try:
        ticks = 0
        while args.max_ticks is None or ticks < args.max_ticks:
            created, answered = simulator.tick(datetime.now(UTC))
            ticks += 1
            print(
                f"tick: +{created} ticket, +{answered} answers; "
                f"session totals created={simulator.created}, answered={simulator.answered}, "
                f"scheduled={len(simulator.pending_responses)}"
            )
            if args.max_ticks is None or ticks < args.max_ticks:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print(
            f"stopped: created={simulator.created}, answered={simulator.answered}, "
            f"still scheduled={len(simulator.pending_responses)}"
        )
        return 0
    print(
        f"completed: created={simulator.created}, answered={simulator.answered}, "
        f"still scheduled={len(simulator.pending_responses)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(run())
