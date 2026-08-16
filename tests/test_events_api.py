import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import InboundEvent, OutboxNotification, SLATransition, Ticket
from app.schemas import parse_inbound_event
from app.services.events import EventService
from app.services.faults import FailurePoint
from tests.factories import customer_event, employee_event, fail_at

pytestmark = pytest.mark.postgres


async def test_api_create_list_filter_and_close_ticket(client: AsyncClient) -> None:
    opened = datetime.now(UTC)
    create_response = await client.post(
        "/api/events", json=customer_event(occurred_at=opened, direction="support")
    )
    assert create_response.status_code == 202
    assert create_response.json()["outcome"] == "created"

    assert (await client.get("/api/tickets", params={"direction": "sales"})).json()["total"] == 0
    ticket_list = await client.get("/api/tickets", params={"direction": "support"})
    assert ticket_list.status_code == 200
    ticket = ticket_list.json()["items"][0]
    assert ticket["source_ticket_id"] == "ticket-1"
    assert "external_id" not in ticket
    assert ticket["sla_status"] == "normal"

    close_response = await client.post(
        "/api/events", json=employee_event(occurred_at=opened + timedelta(seconds=15))
    )
    assert close_response.status_code == 202
    assert close_response.json()["outcome"] == "closed"
    assert (await client.get("/api/tickets")).json()["total"] == 0


async def test_twenty_parallel_duplicate_events_create_one_ticket(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = customer_event(occurred_at=datetime.now(UTC))
    responses = await asyncio.gather(*(client.post("/api/events", json=payload) for _ in range(20)))

    assert all(response.status_code == 202 for response in responses)
    outcomes = [response.json()["outcome"] for response in responses]
    assert outcomes.count("created") == 1
    assert outcomes.count("duplicate") == 19
    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(Ticket.id))) == 1


async def test_event_and_ticket_creation_are_one_atomic_transaction(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = parse_inbound_event(customer_event(occurred_at=datetime.now(UTC)))
    failing_service = EventService(
        warning_seconds=60,
        overdue_seconds=180,
        fault_injector=fail_at(FailurePoint.AFTER_EVENT_INSERT),
    )

    async with session_factory() as session:
        try:
            await failing_service.process(session, payload)
        except RuntimeError as exc:
            assert "Injected failure" in str(exc)
        else:
            raise AssertionError("Injected failure was not raised")

    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 0
        assert await session.scalar(select(func.count(Ticket.id))) == 0

    async with session_factory() as session:
        service = EventService(warning_seconds=60, overdue_seconds=180)
        result = await service.process(session, payload)
        assert result.outcome == "created"
    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(Ticket.id))) == 1


async def test_first_response_time_never_changes_after_close(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime.now(UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    await client.post(
        "/api/events", json=employee_event(occurred_at=opened + timedelta(seconds=17))
    )
    response = await client.post(
        "/api/events",
        json=employee_event(
            external_id="event-response-2",
            occurred_at=opened + timedelta(seconds=90),
        ),
    )
    assert response.json()["outcome"] == "already_closed"
    async with session_factory() as session:
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.first_response_seconds == 17


async def test_late_response_creates_missed_thresholds_before_closing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))

    response = await client.post(
        "/api/events", json=employee_event(occurred_at=opened + timedelta(seconds=200))
    )

    assert response.status_code == 202
    assert response.json()["outcome"] == "closed"
    async with session_factory() as session:
        transitions = list(await session.scalars(select(SLATransition)))
        notifications = list(await session.scalars(select(OutboxNotification)))
        ticket = await session.scalar(select(Ticket))
    assert {row.status for row in transitions} == {"warning", "overdue"}
    assert len(notifications) == 2
    assert all(row.payload["detected_on_close"] is True for row in notifications)
    assert ticket is not None and ticket.first_response_seconds == 200

    metrics = await client.get(
        "/api/metrics",
        params={"from": opened.isoformat(), "to": (opened + timedelta(seconds=300)).isoformat()},
    )
    assert metrics.json()["overdue"] == 1


async def test_late_response_transition_and_event_roll_back_then_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    service = EventService(warning_seconds=60, overdue_seconds=180)
    failing_service = EventService(
        warning_seconds=60,
        overdue_seconds=180,
        fault_injector=fail_at(FailurePoint.AFTER_SLA_TRANSITION),
    )
    customer = parse_inbound_event(customer_event(occurred_at=opened))
    response = parse_inbound_event(
        employee_event(occurred_at=opened + timedelta(seconds=200))
    )
    async with session_factory() as session:
        await service.process(session, customer)
    async with session_factory() as session:
        with pytest.raises(RuntimeError, match="Injected failure"):
            await failing_service.process(session, response)

    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(SLATransition.id))) == 0
        assert await session.scalar(select(func.count(OutboxNotification.id))) == 0
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None and ticket.closed_at is None

    async with session_factory() as session:
        result = await service.process(session, response)
        assert result.outcome == "closed"
    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 2
        assert await session.scalar(select(func.count(SLATransition.id))) == 2
        assert await session.scalar(select(func.count(OutboxNotification.id))) == 2


async def test_unknown_ticket_response_rolls_back_inbound_event(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await client.post(
        "/api/events",
        json=employee_event(ticket_id="not-created", occurred_at=datetime.now(UTC)),
    )
    assert response.status_code == 404
    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 0


async def test_employee_response_requires_employee_id(client: AsyncClient) -> None:
    payload = employee_event(occurred_at=datetime.now(UTC))
    del payload["employee_id"]
    response = await client.post("/api/events", json=payload)
    assert response.status_code == 422
