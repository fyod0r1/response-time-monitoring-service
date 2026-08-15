from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain import EventType, SLAStatus, ensure_utc, utc_now


class InboundEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: str = Field(min_length=1, max_length=128)
    event_type: EventType
    ticket_id: str = Field(min_length=1, max_length=128)
    occurred_at: datetime = Field(default_factory=utc_now)
    customer_id: str | None = Field(default=None, min_length=1, max_length=128)
    employee_id: str | None = Field(default=None, min_length=1, max_length=128)
    channel: str | None = Field(default=None, min_length=1, max_length=64)
    direction: str | None = Field(default=None, min_length=1, max_length=128)
    text: str | None = Field(default=None, min_length=1, max_length=10_000)

    @field_validator(
        "external_id",
        "ticket_id",
        "customer_id",
        "employee_id",
        "channel",
        "direction",
        mode="before",
    )
    @classmethod
    def strip_identifiers(cls, value: str | None) -> str | None:
        # Message text is intentionally excluded: it is user content, not an identifier.
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def validate_event_fields(self) -> "InboundEventRequest":
        self.occurred_at = ensure_utc(self.occurred_at)
        if self.event_type is EventType.CUSTOMER_MESSAGE:
            required = {
                "customer_id": self.customer_id,
                "channel": self.channel,
                "direction": self.direction,
                "text": self.text,
            }
            missing = [name for name, value in required.items() if value is None]
            if missing:
                raise ValueError(f"customer_message requires fields: {', '.join(sorted(missing))}")
        elif self.employee_id is None:
            raise ValueError("employee_response requires field: employee_id")
        return self


class EventAcceptedResponse(BaseModel):
    external_id: str
    ticket_id: str
    duplicate: bool
    outcome: Literal["created", "closed", "already_closed", "duplicate"]


class TicketResponse(BaseModel):
    external_id: str
    customer_id: str
    channel: str
    direction: str
    text: str
    opened_at: datetime
    waiting_seconds: int
    sla_status: SLAStatus


class TicketListResponse(BaseModel):
    items: list[TicketResponse]
    total: int
    generated_at: datetime


class DirectionListResponse(BaseModel):
    items: list[str]


class MetricsResponse(BaseModel):
    period_from: datetime
    period_to: datetime
    created: int
    answered: int
    overdue: int
    median_first_response_seconds: float | None


class HealthResponse(BaseModel):
    status: Literal["ok"]
    database: Literal["ok"]


class ErrorResponse(BaseModel):
    detail: str
    context: dict[str, Any] | None = None
