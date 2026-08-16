from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import EventOutcome, SLAStatus, calculate_sla_status, ensure_utc
from app.models import InboundEvent, Ticket
from app.schemas import CustomerMessageEvent, EmployeeResponseEvent, InboundEventRequest
from app.services.faults import FailurePoint, FaultInjector, ignore_failure
from app.services.sla import create_threshold_transitions


class EventProcessingError(Exception):
    pass


class TicketNotFoundError(EventProcessingError):
    pass


class TicketConflictError(EventProcessingError):
    pass


@dataclass(frozen=True)
class EventResult:
    external_id: str
    ticket_id: str
    duplicate: bool
    outcome: EventOutcome


def _event_insert(session: AsyncSession, values: dict[str, object]) -> Any:
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        return (
            postgresql_insert(InboundEvent)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[InboundEvent.external_id])
            .returning(InboundEvent.id)
        )
    if dialect == "sqlite":
        return (
            sqlite_insert(InboundEvent)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[InboundEvent.external_id])
            .returning(InboundEvent.id)
        )
    raise RuntimeError(f"Unsupported database dialect: {dialect}")


class EventService:
    def __init__(
        self,
        *,
        warning_seconds: int,
        overdue_seconds: int,
        fault_injector: FaultInjector = ignore_failure,
    ) -> None:
        self.warning_seconds = warning_seconds
        self.overdue_seconds = overdue_seconds
        self.fault_injector = fault_injector

    async def process(
        self,
        session: AsyncSession,
        event: InboundEventRequest,
    ) -> EventResult:
        payload = event.model_dump(mode="json")
        try:
            async with session.begin():
                if not await self._register_event(session, event, payload):
                    return await self._duplicate_result(session, event, payload)

                self.fault_injector(FailurePoint.AFTER_EVENT_INSERT)
                if isinstance(event, CustomerMessageEvent):
                    outcome = await self._create_ticket(session, event)
                else:
                    outcome = await self._close_ticket(session, event)
        except IntegrityError as exc:
            raise TicketConflictError(
                f"Event for ticket {event.ticket_id!r} conflicts with stored data"
            ) from exc

        return EventResult(
            external_id=event.external_id,
            ticket_id=event.ticket_id,
            duplicate=False,
            outcome=outcome,
        )

    async def _register_event(
        self,
        session: AsyncSession,
        event: InboundEventRequest,
        payload: dict[str, Any],
    ) -> bool:
        result = await session.execute(
            _event_insert(
                session,
                {
                    "external_id": event.external_id,
                    "event_type": event.event_type.value,
                    "source_ticket_id": event.ticket_id,
                    "occurred_at": event.occurred_at,
                    "payload": payload,
                },
            )
        )
        return result.scalar_one_or_none() is not None

    async def _duplicate_result(
        self,
        session: AsyncSession,
        event: InboundEventRequest,
        payload: dict[str, Any],
    ) -> EventResult:
        existing = await session.scalar(
            select(InboundEvent).where(InboundEvent.external_id == event.external_id)
        )
        if (
            existing is None
            or existing.source_ticket_id != event.ticket_id
            or existing.payload != payload
        ):
            raise TicketConflictError(
                f"Event {event.external_id!r} already exists with a different payload"
            )
        return EventResult(
            external_id=event.external_id,
            ticket_id=event.ticket_id,
            duplicate=True,
            outcome=EventOutcome.DUPLICATE,
        )

    @staticmethod
    async def _create_ticket(
        session: AsyncSession,
        event: CustomerMessageEvent,
    ) -> EventOutcome:
        session.add(
            Ticket(
                source_ticket_id=event.ticket_id,
                customer_id=event.customer_id,
                channel=event.channel,
                direction=event.direction,
                message_text=event.text,
                opened_at=event.occurred_at,
                status=SLAStatus.NORMAL.value,
            )
        )
        await session.flush()
        return EventOutcome.CREATED

    async def _close_ticket(
        self,
        session: AsyncSession,
        event: EmployeeResponseEvent,
    ) -> EventOutcome:
        ticket = await session.scalar(
            select(Ticket).where(Ticket.source_ticket_id == event.ticket_id).with_for_update()
        )
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {event.ticket_id!r} does not exist yet")
        if ensure_utc(event.occurred_at) < ensure_utc(ticket.opened_at):
            raise TicketConflictError(
                f"Response for ticket {event.ticket_id!r} predates its opening"
            )
        if ticket.closed_at is not None:
            return EventOutcome.ALREADY_CLOSED

        target = calculate_sla_status(
            ticket.opened_at,
            event.occurred_at,
            warning_seconds=self.warning_seconds,
            overdue_seconds=self.overdue_seconds,
        )
        await create_threshold_transitions(
            session,
            ticket,
            target,
            transitioned_at=event.occurred_at,
            detected_on_close=True,
            fault_injector=self.fault_injector,
        )
        ticket.closed_at = event.occurred_at
        ticket.first_response_seconds = (
            ensure_utc(event.occurred_at) - ensure_utc(ticket.opened_at)
        ).total_seconds()
        return EventOutcome.CLOSED
