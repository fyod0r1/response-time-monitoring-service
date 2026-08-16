from datetime import datetime
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.domain import SLAStatus, calculate_sla_status, utc_now, waiting_seconds
from app.models import SLATransition, Ticket
from app.schemas import DirectionListResponse, MetricsResponse, TicketListResponse, TicketResponse


class QueryService:
    def __init__(self, warning_seconds: int, overdue_seconds: int) -> None:
        self.warning_seconds = warning_seconds
        self.overdue_seconds = overdue_seconds

    async def open_tickets(
        self,
        session: AsyncSession,
        *,
        direction: str | None = None,
        limit: int = 200,
        now: datetime | None = None,
    ) -> TicketListResponse:
        generated_at = now or utc_now()
        criteria: list[ColumnElement[bool]] = [Ticket.closed_at.is_(None)]
        if direction is not None:
            criteria.append(Ticket.direction == direction)

        total = await session.scalar(select(func.count(Ticket.id)).where(*criteria))
        result = await session.scalars(
            select(Ticket).where(*criteria).order_by(Ticket.opened_at).limit(limit)
        )
        tickets = list(result)
        items = [
            TicketResponse(
                source_ticket_id=ticket.source_ticket_id,
                customer_id=ticket.customer_id,
                channel=ticket.channel,
                direction=ticket.direction,
                text=ticket.message_text,
                opened_at=ticket.opened_at,
                waiting_seconds=waiting_seconds(ticket.opened_at, generated_at),
                sla_status=calculate_sla_status(
                    ticket.opened_at,
                    generated_at,
                    warning_seconds=self.warning_seconds,
                    overdue_seconds=self.overdue_seconds,
                ),
            )
            for ticket in tickets
        ]
        return TicketListResponse(items=items, total=total or 0, generated_at=generated_at)

    async def directions(self, session: AsyncSession) -> DirectionListResponse:
        values = await session.scalars(
            select(Ticket.direction)
            .where(Ticket.closed_at.is_(None))
            .distinct()
            .order_by(Ticket.direction)
        )
        return DirectionListResponse(items=list(values))

    async def metrics(
        self,
        session: AsyncSession,
        *,
        period_from: datetime,
        period_to: datetime,
    ) -> MetricsResponse:
        created = await session.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.opened_at >= period_from, Ticket.opened_at < period_to
            )
        )
        answered = await session.scalar(
            select(func.count(Ticket.id)).where(
                Ticket.closed_at >= period_from, Ticket.closed_at < period_to
            )
        )
        overdue = await session.scalar(
            select(func.count(SLATransition.id)).where(
                SLATransition.status == SLAStatus.OVERDUE.value,
                SLATransition.transitioned_at >= period_from,
                SLATransition.transitioned_at < period_to,
            )
        )
        response_times = [
            value
            for value in await session.scalars(
                select(Ticket.first_response_seconds).where(
                    Ticket.closed_at >= period_from,
                    Ticket.closed_at < period_to,
                    Ticket.first_response_seconds.is_not(None),
                )
            )
            if value is not None
        ]
        return MetricsResponse(
            period_from=period_from,
            period_to=period_to,
            created=created or 0,
            answered=answered or 0,
            overdue=overdue or 0,
            median_first_response_seconds=(
                float(median(response_times)) if response_times else None
            ),
        )
