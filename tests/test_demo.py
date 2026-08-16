from __future__ import annotations

from datetime import UTC, datetime
from random import Random
from threading import Lock
from typing import Any

from scripts.demo import LiveSimulator, seed_presentation_data


class FakeDemoApi:
    def __init__(self) -> None:
        self.lock = Lock()
        self.events: dict[str, dict[str, Any]] = {}
        self.open_tickets: dict[str, dict[str, Any]] = {}

    def __call__(
        self, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if path.startswith("/api/tickets"):
            return {"items": list(self.open_tickets.values()), "total": len(self.open_tickets)}
        assert path == "/api/events"
        assert payload is not None
        with self.lock:
            external_id = payload["external_id"]
            if external_id in self.events:
                return {
                    "outcome": "duplicate",
                    "external_id": external_id,
                    "ticket_id": payload["ticket_id"],
                    "duplicate": True,
                }
            self.events[external_id] = payload
            ticket_id = payload["ticket_id"]
            if payload["event_type"] == "customer_message":
                self.open_tickets[ticket_id] = {"source_ticket_id": ticket_id}
                outcome = "created"
            else:
                self.open_tickets.pop(ticket_id)
                outcome = "closed"
            return {
                "outcome": outcome,
                "external_id": external_id,
                "ticket_id": ticket_id,
                "duplicate": False,
            }


def test_initial_dataset_includes_idempotency_sla_and_answered_examples() -> None:
    api = FakeDemoApi()
    now = datetime(2026, 8, 16, 12, tzinfo=UTC)

    suffix = seed_presentation_data(api, now=now)

    customer_events = [
        event for event in api.events.values() if event["event_type"] == "customer_message"
    ]
    response_events = [
        event for event in api.events.values() if event["event_type"] == "employee_response"
    ]
    assert len(customer_events) == 7
    assert len(response_events) == 3
    assert len(api.open_tickets) == 4
    assert {event["ticket_id"] for event in response_events} == {
        f"demo-answered-{suffix}-ticket-{index}" for index in range(3)
    }


def test_live_tick_creates_ticket_then_sends_scheduled_response() -> None:
    api = FakeDemoApi()
    simulator = LiveSimulator(api, random_source=Random(7), answer_rate=1.0)
    started_at = datetime(2026, 8, 16, 12, tzinfo=UTC)

    assert simulator.tick(started_at) == (1, 0)
    assert len(simulator.pending_responses) == 1
    scheduled = simulator.pending_responses[0]

    assert simulator.tick(scheduled.answer_at) == (1, 1)
    response = api.events[scheduled.event_id]
    assert response["event_type"] == "employee_response"
    assert response["ticket_id"] == scheduled.ticket_id
    assert response["occurred_at"] == scheduled.answer_at.isoformat()
    assert simulator.created == 2
    assert simulator.answered == 1


def test_live_tick_can_leave_ticket_unanswered() -> None:
    api = FakeDemoApi()
    simulator = LiveSimulator(api, random_source=Random(3), answer_rate=0.0)

    simulator.tick(datetime(2026, 8, 16, 12, tzinfo=UTC))

    assert simulator.created == 1
    assert simulator.pending_responses == []
    assert len(api.open_tickets) == 1
