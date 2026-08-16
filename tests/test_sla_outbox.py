import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.domain import OutboxStatus
from app.models import OutboxNotification, SLATransition
from app.services.faults import FailurePoint
from app.services.outbox import NotificationMessage, OutboxProcessor
from app.services.sla import SLAService
from tests.factories import customer_event, fail_at

pytestmark = pytest.mark.postgres


class SlowNotificationAdapter:
    def __init__(self, delay: float = 1.0) -> None:
        self.delay = delay
        self.started = asyncio.Event()
        self.sent: list[str] = []

    async def send(self, message: NotificationMessage) -> None:
        self.started.set()
        await asyncio.sleep(self.delay)
        self.sent.append(message.outbox_id)


async def test_repeated_sla_scan_creates_each_threshold_once(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    service = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )

    assert await service.scan(now=opened + timedelta(seconds=61)) == 1
    assert await service.scan(now=opened + timedelta(seconds=90)) == 0
    assert await service.scan(now=opened + timedelta(seconds=181)) == 1
    assert await service.scan(now=opened + timedelta(seconds=300)) == 0

    async with session_factory() as session:
        transitions = list(
            await session.scalars(select(SLATransition).order_by(SLATransition.status))
        )
        assert {row.status for row in transitions} == {"warning", "overdue"}
        assert await session.scalar(select(func.count(OutboxNotification.id))) == 2


async def test_slow_notification_does_not_block_health_or_tickets(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    sla = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    assert await sla.scan(now=opened + timedelta(seconds=61)) == 1

    adapter = SlowNotificationAdapter(delay=1.0)
    processor = OutboxProcessor(session_factory, adapter)
    processing = asyncio.create_task(processor.process_batch())
    await asyncio.wait_for(adapter.started.wait(), timeout=0.5)

    started = time.perf_counter()
    health, tickets = await asyncio.gather(client.get("/health"), client.get("/api/tickets"))
    elapsed = time.perf_counter() - started

    assert health.status_code == 200
    assert tickets.status_code == 200
    assert elapsed < 0.5
    assert await processing == 1
    async with session_factory() as session:
        row = await session.scalar(select(OutboxNotification))
        assert row is not None
        assert row.status == OutboxStatus.SENT.value


async def test_failed_delivery_is_rescheduled(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    class FailingAdapter:
        async def send(self, message: NotificationMessage) -> None:
            raise ConnectionError("messenger unavailable")

    opened = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    sla = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    scan_time = opened + timedelta(seconds=61)
    await sla.scan(now=scan_time)
    processor = OutboxProcessor(
        session_factory, FailingAdapter(), max_attempts=3, retry_base_seconds=2
    )

    assert await processor.process_batch(now=scan_time) == 1
    async with session_factory() as session:
        row = await session.scalar(select(OutboxNotification))
        assert row is not None
        assert row.status == OutboxStatus.PENDING.value
        assert row.attempts == 1
        assert row.last_error == "messenger unavailable"


async def test_transition_and_outbox_roll_back_atomically(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    failing_service = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
        fault_injector=fail_at(FailurePoint.AFTER_SLA_TRANSITION),
    )
    try:
        await failing_service.scan(now=opened + timedelta(seconds=61))
    except RuntimeError as exc:
        assert "Injected failure" in str(exc)
    else:
        raise AssertionError("Injected failure was not raised")
    async with session_factory() as session:
        assert await session.scalar(select(func.count(SLATransition.id))) == 0
        assert await session.scalar(select(func.count(OutboxNotification.id))) == 0
    service = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    assert await service.scan(now=opened + timedelta(seconds=61)) == 1
    async with session_factory() as session:
        assert await session.scalar(select(func.count(SLATransition.id))) == 1
        row = await session.scalar(select(OutboxNotification))
        assert row is not None and row.payload["detected_on_close"] is False
