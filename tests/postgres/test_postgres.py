import asyncio
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain import OutboxStatus
from app.models import (
    InboundEvent,
    NotificationDelivery,
    OutboxNotification,
    SLATransition,
    Ticket,
)
from app.schemas import parse_inbound_event
from app.services.events import EventService, TicketConflictError
from app.services.faults import FailurePoint
from app.services.outbox import (
    DatabaseNotificationAdapter,
    NotificationMessage,
    OutboxProcessor,
)
from app.services.sla import SLAService
from tests.factories import customer_event, employee_event, fail_at

pytestmark = pytest.mark.postgres


async def process(factory: async_sessionmaker[AsyncSession], payload: dict[str, object]):
    async with factory() as session:
        return await EventService(warning_seconds=60, overdue_seconds=180).process(
            session, parse_inbound_event(payload)
        )


async def test_twenty_identical_events_are_idempotent_on_postgres(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = customer_event(occurred_at=datetime.now(UTC))
    results = await asyncio.gather(*(process(pg_session_factory, payload) for _ in range(20)))
    assert sum(result.duplicate for result in results) == 19
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(Ticket.id))) == 1


async def test_event_and_ticket_roll_back_and_recover_on_postgres(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = parse_inbound_event(customer_event(occurred_at=datetime.now(UTC)))
    failing_service = EventService(
        warning_seconds=60,
        overdue_seconds=180,
        fault_injector=fail_at(FailurePoint.AFTER_EVENT_INSERT),
    )
    async with pg_session_factory() as session:
        with pytest.raises(RuntimeError, match="Injected failure"):
            await failing_service.process(session, payload)
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 0
        assert await session.scalar(select(func.count(Ticket.id))) == 0

    async with pg_session_factory() as session:
        service = EventService(warning_seconds=60, overdue_seconds=180)
        assert (await service.process(session, payload)).outcome == "created"
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(Ticket.id))) == 1


async def test_competing_ticket_creations_and_responses_are_serialized(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime.now(UTC)
    first = customer_event(external_id="a", ticket_id="shared", occurred_at=opened)
    second = customer_event(external_id="b", ticket_id="shared", occurred_at=opened)
    created = await asyncio.gather(
        process(pg_session_factory, first), process(pg_session_factory, second),
        return_exceptions=True,
    )
    assert sum(isinstance(item, TicketConflictError) for item in created) == 1
    responses = [
        employee_event(
            external_id=f"r{i}",
            ticket_id="shared",
            occurred_at=opened + timedelta(seconds=i + 1),
        )
        for i in range(8)
    ]
    await asyncio.gather(*(process(pg_session_factory, item) for item in responses))
    async with pg_session_factory() as session:
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None and ticket.first_response_seconds in range(1, 9)


async def test_two_sla_and_outbox_workers_use_skip_locked(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime.now(UTC) - timedelta(seconds=200)
    for index in range(12):
        await process(
            pg_session_factory,
            customer_event(external_id=f"e{index}", ticket_id=f"t{index}", occurred_at=opened),
        )
    workers = [
        SLAService(pg_session_factory, warning_seconds=60, overdue_seconds=180)
        for _ in range(2)
    ]
    counts = await asyncio.gather(
        *(item.scan(now=opened + timedelta(seconds=200)) for item in workers)
    )
    assert sum(counts) == 24
    processors = [
        OutboxProcessor(
            pg_session_factory,
            DatabaseNotificationAdapter(pg_session_factory),
            batch_size=12,
        )
        for _ in range(2)
    ]
    claimed = await asyncio.gather(*(item.process_batch() for item in processors))
    assert sum(claimed) == 24
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(NotificationDelivery.id))) == 24
        assert await session.scalar(
            select(func.count(OutboxNotification.id)).where(
                OutboxNotification.status == OutboxStatus.SENT.value
            )
        ) == 24


async def test_late_response_and_sla_scan_are_serialized_without_missing_thresholds(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime.now(UTC) - timedelta(seconds=200)
    await process(pg_session_factory, customer_event(occurred_at=opened))
    response = employee_event(occurred_at=opened + timedelta(seconds=200))
    sla = SLAService(pg_session_factory, warning_seconds=60, overdue_seconds=180)

    await asyncio.gather(
        sla.scan(now=opened + timedelta(seconds=201)),
        process(pg_session_factory, response),
    )

    async with pg_session_factory() as session:
        ticket = await session.scalar(select(Ticket))
        transitions = list(await session.scalars(select(SLATransition)))
        notifications = list(await session.scalars(select(OutboxNotification)))
    assert ticket is not None and ticket.closed_at is not None
    assert {row.status for row in transitions} == {"warning", "overdue"}
    assert len(notifications) == 2


async def test_late_response_rolls_back_on_failure_and_recovers_on_redelivery(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    opened = datetime.now(UTC) - timedelta(seconds=200)
    await process(pg_session_factory, customer_event(occurred_at=opened))
    payload = parse_inbound_event(
        employee_event(occurred_at=opened + timedelta(seconds=200))
    )
    service = EventService(warning_seconds=60, overdue_seconds=180)
    failing_service = EventService(
        warning_seconds=60,
        overdue_seconds=180,
        fault_injector=fail_at(FailurePoint.AFTER_SLA_TRANSITION),
    )
    async with pg_session_factory() as session:
        with pytest.raises(RuntimeError, match="Injected failure"):
            await failing_service.process(session, payload)
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(SLATransition.id))) == 0
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None and ticket.closed_at is None

    async with pg_session_factory() as session:
        assert (await service.process(session, payload)).outcome == "closed"
    async with pg_session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 2
        assert await session.scalar(select(func.count(SLATransition.id))) == 2
        assert await session.scalar(select(func.count(OutboxNotification.id))) == 2


async def test_slow_adapter_does_not_block_postgres_backed_http(
    pg_client: AsyncClient,
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class SlowAdapter:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def send(self, message: NotificationMessage) -> None:
            self.started.set()
            await asyncio.sleep(1)

    opened = datetime.now(UTC) - timedelta(seconds=61)
    await pg_client.post("/api/events", json=customer_event(occurred_at=opened))
    await SLAService(
        pg_session_factory, warning_seconds=60, overdue_seconds=180
    ).scan(now=opened + timedelta(seconds=61))
    adapter = SlowAdapter()
    processing = asyncio.create_task(OutboxProcessor(pg_session_factory, adapter).process_batch())
    await asyncio.wait_for(adapter.started.wait(), timeout=0.5)

    started = time.perf_counter()
    health, tickets = await asyncio.gather(
        pg_client.get("/health"), pg_client.get("/api/tickets")
    )
    elapsed = time.perf_counter() - started

    assert health.status_code == tickets.status_code == 200
    assert elapsed < 0.5
    assert await processing == 1


def test_real_migrations_round_trip_and_schema(pg_url: str) -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = pg_url
    for arguments in [
        ["downgrade", "base"], ["upgrade", "head"], ["check"],
    ]:
        subprocess.run(
            [sys.executable, "-m", "alembic", *arguments], check=True, env=environment
        )


async def test_expected_constraints_and_indexes_exist(pg_engine: AsyncEngine) -> None:
    def inspect_schema(connection):
        schema = inspect(connection)
        return {
            "inbound_columns": {
                item["name"] for item in schema.get_columns("inbound_events")
            },
            "ticket_columns": {item["name"] for item in schema.get_columns("tickets")},
            "ticket_unique": {
                item["name"] for item in schema.get_unique_constraints("tickets")
            },
            "ticket_indexes": {item["name"] for item in schema.get_indexes("tickets")},
            "outbox_unique": {
                item["name"] for item in schema.get_unique_constraints("outbox_notifications")
            },
        }

    async with pg_engine.connect() as connection:
        values = await connection.run_sync(inspect_schema)
    assert "source_ticket_id" in values["inbound_columns"]
    assert "ticket_external_id" not in values["inbound_columns"]
    assert "source_ticket_id" in values["ticket_columns"]
    assert "external_id" not in values["ticket_columns"]
    assert "uq_tickets_source_ticket_id" in values["ticket_unique"]
    assert "ix_tickets_open_direction" in values["ticket_indexes"]
    assert "uq_outbox_ticket_threshold" in values["outbox_unique"]
