from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from app.api.dependencies import SessionDependency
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
from app.services.events import EventService, TicketConflictError, TicketNotFoundError
from app.services.queries import QueryService

router = APIRouter()


def _query_service(request: Request) -> QueryService:
    settings = request.app.state.settings
    return QueryService(
        settings.warning_threshold_seconds,
        settings.overdue_threshold_seconds,
    )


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
    request: Request,
    event: InboundEventRequest,
    session: SessionDependency,
) -> EventAcceptedResponse:
    try:
        settings = request.app.state.settings
        result = await EventService(
            warning_seconds=settings.warning_threshold_seconds,
            overdue_seconds=settings.overdue_threshold_seconds,
        ).process(session, event)
    except TicketNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TicketConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return EventAcceptedResponse(**result.__dict__)


@router.get("/api/tickets", response_model=TicketListResponse)
async def list_tickets(
    request: Request,
    session: SessionDependency,
    direction: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> TicketListResponse:
    return await _query_service(request).open_tickets(session, direction=direction, limit=limit)


@router.get("/api/directions", response_model=DirectionListResponse)
async def list_directions(request: Request, session: SessionDependency) -> DirectionListResponse:
    return await _query_service(request).directions(session)


@router.get("/api/metrics", response_model=MetricsResponse)
async def get_metrics(
    request: Request,
    session: SessionDependency,
    period_from: Annotated[
        str | None, Query(alias="from", description="Inclusive ISO-8601 timestamp")
    ] = None,
    period_to: Annotated[
        str | None, Query(alias="to", description="Exclusive ISO-8601 timestamp")
    ] = None,
) -> MetricsResponse:
    from datetime import datetime

    try:
        end = ensure_utc(datetime.fromisoformat(period_to)) if period_to else utc_now()
        start = (
            ensure_utc(datetime.fromisoformat(period_from))
            if period_from
            else end - timedelta(days=1)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="from/to must be ISO-8601 timestamps") from exc
    if start >= end:
        raise HTTPException(status_code=422, detail="from must be earlier than to")
    return await _query_service(request).metrics(
        session, period_from=start, period_to=end
    )


@router.get("/health", response_model=HealthResponse)
async def health(session: SessionDependency) -> HealthResponse:
    await session.execute(select(1))
    return HealthResponse(status="ok", database="ok")
