from datetime import datetime

from app.services.faults import FailurePoint, FaultInjector


def fail_at(expected: FailurePoint) -> FaultInjector:
    def inject(actual: FailurePoint) -> None:
        if actual is expected:
            raise RuntimeError(f"Injected failure at {actual.value}")

    return inject


def customer_event(
    *,
    external_id: str = "event-customer-1",
    ticket_id: str = "ticket-1",
    occurred_at: datetime,
    direction: str = "sales",
) -> dict[str, object]:
    return {
        "external_id": external_id,
        "event_type": "customer_message",
        "ticket_id": ticket_id,
        "occurred_at": occurred_at.isoformat(),
        "customer_id": "customer-42",
        "channel": "crm-chat",
        "direction": direction,
        "text": "Подскажите, пожалуйста, статус моего заказа",
    }


def employee_event(
    *,
    external_id: str = "event-response-1",
    ticket_id: str = "ticket-1",
    occurred_at: datetime,
) -> dict[str, object]:
    return {
        "external_id": external_id,
        "event_type": "employee_response",
        "ticket_id": ticket_id,
        "occurred_at": occurred_at.isoformat(),
        "employee_id": "employee-7",
    }
