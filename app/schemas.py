from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.domain import EventOutcome, EventType, SLAStatus, ensure_utc


class InboundEventBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: str = Field(min_length=1, max_length=128)
    ticket_id: str = Field(min_length=1, max_length=128)
    occurred_at: datetime

    @field_validator(
        "external_id",
        "ticket_id",
        mode="before",
    )
    @classmethod
    def strip_identifiers(cls, value: str) -> str:
        return value.strip()

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class CustomerMessageEvent(InboundEventBase):
    event_type: Literal[EventType.CUSTOMER_MESSAGE]
    customer_id: str = Field(min_length=1, max_length=128)
    channel: str = Field(min_length=1, max_length=64)
    direction: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=10_000)

    @field_validator("customer_id", "channel", "direction", mode="before")
    @classmethod
    def strip_customer_identifiers(cls, value: str) -> str:
        # Message text is intentionally excluded: it is user content, not an identifier.
        return value.strip()


class EmployeeResponseEvent(InboundEventBase):
    event_type: Literal[EventType.EMPLOYEE_RESPONSE]
    employee_id: str = Field(min_length=1, max_length=128)

    @field_validator("employee_id", mode="before")
    @classmethod
    def strip_employee_id(cls, value: str) -> str:
        return value.strip()


InboundEventRequest = Annotated[
    CustomerMessageEvent | EmployeeResponseEvent,
    Field(discriminator="event_type"),
]
INBOUND_EVENT_ADAPTER: TypeAdapter[InboundEventRequest] = TypeAdapter(InboundEventRequest)


def parse_inbound_event(value: object) -> InboundEventRequest:
    return INBOUND_EVENT_ADAPTER.validate_python(value)


class EventAcceptedResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    external_id: str
    ticket_id: str
    duplicate: bool
    outcome: EventOutcome


class TicketResponse(BaseModel):
    source_ticket_id: str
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
