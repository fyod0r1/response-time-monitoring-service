from datetime import UTC, datetime
from enum import StrEnum


class EventType(StrEnum):
    CUSTOMER_MESSAGE = "customer_message"
    EMPLOYEE_RESPONSE = "employee_response"


class EventOutcome(StrEnum):
    CREATED = "created"
    CLOSED = "closed"
    ALREADY_CLOSED = "already_closed"
    DUPLICATE = "duplicate"


class SLAStatus(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    OVERDUE = "overdue"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SENT = "sent"
    DEAD = "dead"


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def waiting_seconds(opened_at: datetime, now: datetime) -> int:
    return max(0, int((ensure_utc(now) - ensure_utc(opened_at)).total_seconds()))


def calculate_sla_status(
    opened_at: datetime,
    now: datetime,
    *,
    warning_seconds: int,
    overdue_seconds: int,
) -> SLAStatus:
    elapsed = max(0.0, (ensure_utc(now) - ensure_utc(opened_at)).total_seconds())
    if elapsed > overdue_seconds:
        return SLAStatus.OVERDUE
    if elapsed > warning_seconds:
        return SLAStatus.WARNING
    return SLAStatus.NORMAL


def thresholds_crossed(current: SLAStatus, target: SLAStatus) -> list[SLAStatus]:
    order = [SLAStatus.NORMAL, SLAStatus.WARNING, SLAStatus.OVERDUE]
    return order[order.index(current) + 1 : order.index(target) + 1]
