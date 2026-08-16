from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.api.dependencies import EventServiceDependency, QueryServiceDependency, SessionDependency
from app.domain import ensure_utc, utc_now
from app.schemas import (
    DirectionListResponse,
    ErrorResponse,
    EventAcceptedResponse,
    HealthResponse,
    InboundEventRequest,
    MetricsResponse,
    TicketListResponse,
)
from app.services.events import TicketConflictError, TicketNotFoundError

router = APIRouter()


def resolve_metrics_period(
    period_from: datetime | None,
    period_to: datetime | None,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    end = ensure_utc(period_to) if period_to else (now or utc_now())
    start = ensure_utc(period_from) if period_from else end - timedelta(days=1)
    if start >= end:
        raise ValueError("from must be earlier than to")
    return start, end


@router.post(
    "/api/events",
    response_model=EventAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        404: {"model": ErrorResponse, "description": "Referenced ticket does not exist"},
        409: {"model": ErrorResponse, "description": "Event or ticket conflicts with stored data"},
        422: {"description": "Request validation error"},
    },
)
async def receive_event(
    event: InboundEventRequest,
    session: SessionDependency,
    service: EventServiceDependency,
) -> EventAcceptedResponse:
    try:
        result = await service.process(session, event)
    except TicketNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TicketConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return EventAcceptedResponse.model_validate(result)


@router.get("/api/tickets", response_model=TicketListResponse)
async def list_tickets(
    session: SessionDependency,
    service: QueryServiceDependency,
    direction: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> TicketListResponse:
    return await service.open_tickets(session, direction=direction, limit=limit)


@router.get("/api/directions", response_model=DirectionListResponse)
async def list_directions(
    session: SessionDependency,
    service: QueryServiceDependency,
) -> DirectionListResponse:
    return await service.directions(session)


@router.get("/api/metrics", response_model=MetricsResponse)
async def get_metrics(
    session: SessionDependency,
    service: QueryServiceDependency,
    period_from: Annotated[
        datetime | None, Query(alias="from", description="Inclusive ISO-8601 timestamp")
    ] = None,
    period_to: Annotated[
        datetime | None, Query(alias="to", description="Exclusive ISO-8601 timestamp")
    ] = None,
) -> MetricsResponse:
    try:
        start, end = resolve_metrics_period(period_from, period_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await service.metrics(session, period_from=start, period_to=end)


@router.get("/health", response_model=HealthResponse)
async def health(session: SessionDependency) -> HealthResponse:
    await session.execute(select(1))
    return HealthResponse(status="ok", database="ok")
