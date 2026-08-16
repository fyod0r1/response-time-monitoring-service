import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.domain import OutboxStatus, ensure_utc
from app.models import NotificationDelivery, OutboxNotification
from app.services.outbox import DatabaseNotificationAdapter, NotificationMessage, OutboxProcessor
from app.services.sla import SLAService
from tests.factories import customer_event

pytestmark = pytest.mark.postgres


async def make_outbox(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    count: int = 1,
) -> datetime:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(count):
        await client.post(
            "/api/events",
            json=customer_event(
                external_id=f"event-{index}", ticket_id=f"ticket-{index}", occurred_at=opened
            ),
        )
    service = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    await service.scan(now=opened + timedelta(seconds=61))
    return opened + timedelta(seconds=61)


async def test_database_adapter_is_idempotent(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    now = await make_outbox(client, session_factory, settings)
    async with session_factory() as session:
        row = await session.scalar(select(OutboxNotification))
        assert row is not None
        message = NotificationMessage(row.id, row.destination, row.payload)
    adapter = DatabaseNotificationAdapter(session_factory)
    await adapter.send(message)
    await adapter.send(message)
    async with session_factory() as session:
        assert await session.scalar(select(func.count(NotificationDelivery.id))) == 1
    processor = OutboxProcessor(session_factory, adapter)
    assert await processor.process_batch(now=now) == 1


async def test_batch_size_future_availability_backoff_dead_and_error_truncation(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    class Fails:
        async def send(self, message: NotificationMessage) -> None:
            raise ConnectionError("x" * 3_000)

    now = await make_outbox(client, session_factory, settings, count=2)
    async with session_factory() as session, session.begin():
        first = await session.scalar(select(OutboxNotification).order_by(OutboxNotification.id))
        assert first is not None
        first.available_at = now + timedelta(seconds=10)
    processor = OutboxProcessor(
        session_factory, Fails(), max_attempts=2, retry_base_seconds=2, batch_size=1
    )
    assert await processor.process_batch(now=now) == 1
    async with session_factory() as session:
        pending = await session.scalar(
            select(OutboxNotification).where(OutboxNotification.attempts == 1)
        )
        assert pending is not None
        assert pending.status == OutboxStatus.PENDING.value
        assert ensure_utc(pending.available_at) == now + timedelta(seconds=2)
        assert len(pending.last_error or "") == 2_000
    assert await processor.process_batch(now=now + timedelta(seconds=1)) == 0
    assert await processor.process_batch(now=now + timedelta(seconds=2)) == 1
    async with session_factory() as session:
        dead = await session.scalar(
            select(OutboxNotification).where(OutboxNotification.attempts == 2)
        )
        assert dead is not None and dead.status == OutboxStatus.DEAD.value


async def test_stale_claim_is_recovered_and_cancellation_releases_batch(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    class Blocks:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def send(self, message: NotificationMessage) -> None:
            self.started.set()
            await asyncio.Event().wait()

    now = await make_outbox(client, session_factory, settings, count=2)
    async with session_factory() as session, session.begin():
        await session.execute(
            update(OutboxNotification).values(
                status=OutboxStatus.PROCESSING.value,
                locked_at=now - timedelta(seconds=100),
            )
        )
    adapter = Blocks()
    processor = OutboxProcessor(session_factory, adapter, lock_timeout_seconds=10)
    task = asyncio.create_task(processor.process_batch(now=now))
    await asyncio.wait_for(adapter.started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with session_factory() as session:
        rows = list(await session.scalars(select(OutboxNotification)))
        assert all(row.status == OutboxStatus.PENDING.value for row in rows)
        assert all(row.locked_at is None for row in rows)


async def test_missing_failed_row_and_empty_release_are_safe(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class Noop:
        async def send(self, message: NotificationMessage) -> None:
            pass

    processor = OutboxProcessor(session_factory, Noop())
    await processor._mark_failed("missing", RuntimeError("gone"), datetime.now(UTC))
    await processor._release([])


async def test_crash_after_side_effect_is_reclaimed_without_second_delivery(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    now = await make_outbox(client, session_factory, settings)
    adapter = DatabaseNotificationAdapter(session_factory)

    class CrashBeforeSent(OutboxProcessor):
        async def _mark_sent(self, outbox_id: str, marked_at: datetime) -> None:
            raise ConnectionError("database result lost after side effect")

    crashing = CrashBeforeSent(session_factory, adapter, lock_timeout_seconds=1)
    with pytest.raises(ConnectionError):
        await crashing.process_batch(now=now)
    recovered = OutboxProcessor(session_factory, adapter, lock_timeout_seconds=1)
    assert await recovered.process_batch(now=now + timedelta(seconds=2)) == 1
    async with session_factory() as session:
        assert await session.scalar(select(func.count(NotificationDelivery.id))) == 1
        row = await session.scalar(select(OutboxNotification))
        assert row is not None and row.status == OutboxStatus.SENT.value


async def test_partial_batch_failure_does_not_block_later_messages(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    now = await make_outbox(client, session_factory, settings, count=2)

    class FirstFails:
        def __init__(self) -> None:
            self.calls = 0

        async def send(self, message: NotificationMessage) -> None:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("temporary")

    assert await OutboxProcessor(session_factory, FirstFails()).process_batch(now=now) == 2
    async with session_factory() as session:
        statuses = list(await session.scalars(select(OutboxNotification.status)))
    assert sorted(statuses) == [OutboxStatus.PENDING.value, OutboxStatus.SENT.value]
