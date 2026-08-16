from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.resources import AppResources
from app.services.events import EventService
from app.services.queries import QueryService


def get_resources(request: Request) -> AppResources:
    resources: AppResources = request.app.state.resources
    return resources


ResourcesDependency = Annotated[AppResources, Depends(get_resources)]


async def get_session(resources: ResourcesDependency) -> AsyncIterator[AsyncSession]:
    async with resources.session_factory() as session:
        yield session


SessionDependency = Annotated[AsyncSession, Depends(get_session)]


def get_event_service(resources: ResourcesDependency) -> EventService:
    settings = resources.settings
    return EventService(
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )


EventServiceDependency = Annotated[EventService, Depends(get_event_service)]


def get_query_service(resources: ResourcesDependency) -> QueryService:
    settings = resources.settings
    return QueryService(
        settings.warning_threshold_seconds,
        settings.overdue_threshold_seconds,
    )


QueryServiceDependency = Annotated[QueryService, Depends(get_query_service)]
