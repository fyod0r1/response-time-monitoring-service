from datetime import datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain import SLAStatus, calculate_sla_status, thresholds_crossed, utc_now
from app.models import OutboxNotification, SLATransition, Ticket
from app.services.faults import FailurePoint, FaultInjector, ignore_failure

logger = structlog.get_logger()


async def create_threshold_transitions(
    session: AsyncSession,
    ticket: Ticket,
    target: SLAStatus,
    *,
    transitioned_at: datetime,
    detected_on_close: bool,
    fault_injector: FaultInjector = ignore_failure,
) -> int:
    """Create every missing threshold and its outbox entry while the ticket is locked."""
    current = SLAStatus(ticket.status)
    crossed = thresholds_crossed(current, target)
    for threshold in crossed:
        transition = SLATransition(
            ticket_id=ticket.id,
            status=threshold.value,
            transitioned_at=transitioned_at,
        )
        session.add(transition)
        await session.flush()
        fault_injector(FailurePoint.AFTER_SLA_TRANSITION)
        session.add(
            OutboxNotification(
                ticket_id=ticket.id,
                transition_id=transition.id,
                threshold=threshold.value,
                destination=ticket.direction,
                payload={
                    "ticket_id": ticket.source_ticket_id,
                    "threshold": threshold.value,
                    "direction": ticket.direction,
                    "customer_id": ticket.customer_id,
                    "channel": ticket.channel,
                    "opened_at": ticket.opened_at.isoformat(),
                    "detected_on_close": detected_on_close,
                },
                available_at=transitioned_at,
            )
        )
    if crossed:
        ticket.status = target.value
    return len(crossed)


class SLAService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        warning_seconds: int,
        overdue_seconds: int,
        batch_size: int = 100,
        fault_injector: FaultInjector = ignore_failure,
    ) -> None:
        self.session_factory = session_factory
        self.warning_seconds = warning_seconds
        self.overdue_seconds = overdue_seconds
        self.batch_size = batch_size
        self.fault_injector = fault_injector

    async def scan(
        self,
        *,
        now: datetime | None = None,
    ) -> int:
        checked_at = now or utc_now()
        warning_cutoff = checked_at - timedelta(seconds=self.warning_seconds)
        transitioned = 0

        async with self.session_factory() as session, session.begin():
            tickets = list(
                await session.scalars(
                    select(Ticket)
                    .where(
                        Ticket.closed_at.is_(None),
                        Ticket.status != SLAStatus.OVERDUE.value,
                        Ticket.opened_at < warning_cutoff,
                    )
                    .order_by(Ticket.opened_at)
                    .limit(self.batch_size)
                    .with_for_update(skip_locked=True)
                )
            )
            for ticket in tickets:
                target = calculate_sla_status(
                    ticket.opened_at,
                    checked_at,
                    warning_seconds=self.warning_seconds,
                    overdue_seconds=self.overdue_seconds,
                )
                transitioned += await create_threshold_transitions(
                    session,
                    ticket,
                    target,
                    transitioned_at=checked_at,
                    detected_on_close=False,
                    fault_injector=self.fault_injector,
                )

        if transitioned:
            logger.info("sla_transitions_created", count=transitioned)
        return transitioned
