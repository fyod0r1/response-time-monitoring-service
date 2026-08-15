from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import EventType, SLAStatus, calculate_sla_status, ensure_utc
from app.models import InboundEvent, Ticket
from app.schemas import InboundEventRequest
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
    outcome: str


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
    def __init__(self, *, warning_seconds: int, overdue_seconds: int) -> None:
        self.warning_seconds = warning_seconds
        self.overdue_seconds = overdue_seconds

    async def process(
        self,
        session: AsyncSession,
        event: InboundEventRequest,
        *,
        fail_after_event_insert: bool = False,
        fail_after_sla_transition: bool = False,
    ) -> EventResult:
        try:
            async with session.begin():
                payload = event.model_dump(mode="json")
                result = await session.execute(
                    _event_insert(
                        session,
                        {
                            "external_id": event.external_id,
                            "event_type": event.event_type.value,
                            "ticket_external_id": event.ticket_id,
                            "occurred_at": event.occurred_at,
                            "payload": payload,
                        },
                    )
                )
                inserted_event_id = result.scalar_one_or_none()
                if inserted_event_id is None:
                    existing = await session.scalar(
                        select(InboundEvent).where(InboundEvent.external_id == event.external_id)
                    )
                    if (
                        existing is None
                        or existing.ticket_external_id != event.ticket_id
                        or existing.payload != payload
                    ):
                        raise TicketConflictError(
                            f"Event {event.external_id!r} already exists with a different payload"
                        )
                    return EventResult(
                        external_id=event.external_id,
                        ticket_id=event.ticket_id,
                        duplicate=True,
                        outcome="duplicate",
                    )

                if fail_after_event_insert:
                    raise RuntimeError("Injected failure after inbound event insert")

                if event.event_type is EventType.CUSTOMER_MESSAGE:
                    session.add(
                        Ticket(
                            external_id=event.ticket_id,
                            customer_id=event.customer_id or "",
                            channel=event.channel or "",
                            direction=event.direction or "",
                            message_text=event.text or "",
                            opened_at=event.occurred_at,
                            status=SLAStatus.NORMAL.value,
                        )
                    )
                    await session.flush()
                    outcome = "created"
                else:
                    ticket = await session.scalar(
                        select(Ticket)
                        .where(Ticket.external_id == event.ticket_id)
                        .with_for_update()
                    )
                    if ticket is None:
                        raise TicketNotFoundError(f"Ticket {event.ticket_id!r} does not exist yet")
                    if ensure_utc(event.occurred_at) < ensure_utc(ticket.opened_at):
                        raise TicketConflictError(
                            f"Response for ticket {event.ticket_id!r} predates its opening"
                        )
                    if ticket.closed_at is not None:
                        outcome = "already_closed"
                    else:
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
                            fail_after_transition=fail_after_sla_transition,
                        )
                        ticket.closed_at = event.occurred_at
                        elapsed = (
                            ensure_utc(event.occurred_at) - ensure_utc(ticket.opened_at)
                        ).total_seconds()
                        ticket.first_response_seconds = elapsed
                        outcome = "closed"

            return EventResult(
                external_id=event.external_id,
                ticket_id=event.ticket_id,
                duplicate=False,
                outcome=outcome,
            )
        except IntegrityError as exc:
            await session.rollback()
            raise TicketConflictError(
                f"Ticket {event.ticket_id!r} already exists for another event"
            ) from exc
