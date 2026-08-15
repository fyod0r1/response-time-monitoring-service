import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import structlog
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain import OutboxStatus, utc_now
from app.models import NotificationDelivery, OutboxNotification

logger = structlog.get_logger()


@dataclass(frozen=True)
class NotificationMessage:
    outbox_id: str
    destination: str
    payload: dict[str, Any]


class NotificationAdapter(Protocol):
    async def send(self, message: NotificationMessage) -> None: ...


class DatabaseNotificationAdapter:
    """Local idempotent adapter: records delivery and emits a structured log."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def send(self, message: NotificationMessage) -> None:
        now = utc_now()
        values = {
            "outbox_id": message.outbox_id,
            "destination": message.destination,
            "payload": message.payload,
            "delivered_at": now,
        }
        async with self.session_factory() as session, session.begin():
            dialect = session.bind.dialect.name if session.bind is not None else ""
            if dialect == "postgresql":
                await session.execute(
                    postgresql_insert(NotificationDelivery)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=[NotificationDelivery.outbox_id])
                )
            elif dialect == "sqlite":
                await session.execute(
                    sqlite_insert(NotificationDelivery)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=[NotificationDelivery.outbox_id])
                )
            else:
                raise RuntimeError(f"Unsupported database dialect: {dialect}")
        logger.info(
            "notification_delivered",
            outbox_id=message.outbox_id,
            destination=message.destination,
            threshold=message.payload.get("threshold"),
        )


class OutboxProcessor:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        adapter: NotificationAdapter,
        *,
        max_attempts: int = 5,
        retry_base_seconds: float = 1.0,
        lock_timeout_seconds: int = 60,
        batch_size: int = 100,
    ) -> None:
        self.session_factory = session_factory
        self.adapter = adapter
        self.max_attempts = max_attempts
        self.retry_base_seconds = retry_base_seconds
        self.lock_timeout_seconds = lock_timeout_seconds
        self.batch_size = batch_size

    async def _claim(self, now: datetime) -> list[NotificationMessage]:
        stale_before = now - timedelta(seconds=self.lock_timeout_seconds)
        async with self.session_factory() as session, session.begin():
            await session.execute(
                update(OutboxNotification)
                .where(
                    OutboxNotification.status == OutboxStatus.PROCESSING.value,
                    OutboxNotification.locked_at < stale_before,
                )
                .values(status=OutboxStatus.PENDING.value, locked_at=None)
            )
            rows = list(
                await session.scalars(
                    select(OutboxNotification)
                    .where(
                        OutboxNotification.status == OutboxStatus.PENDING.value,
                        OutboxNotification.available_at <= now,
                    )
                    .order_by(OutboxNotification.created_at)
                    .limit(self.batch_size)
                    .with_for_update(skip_locked=True)
                )
            )
            messages = []
            for row in rows:
                row.status = OutboxStatus.PROCESSING.value
                row.locked_at = now
                row.attempts += 1
                messages.append(
                    NotificationMessage(
                        outbox_id=row.id,
                        destination=row.destination,
                        payload=row.payload,
                    )
                )
            return messages

    async def _mark_sent(self, outbox_id: str, now: datetime) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(
                update(OutboxNotification)
                .where(OutboxNotification.id == outbox_id)
                .values(
                    status=OutboxStatus.SENT.value,
                    sent_at=now,
                    locked_at=None,
                    last_error=None,
                )
            )

    async def _mark_failed(self, outbox_id: str, error: Exception, now: datetime) -> None:
        async with self.session_factory() as session, session.begin():
            row = await session.get(OutboxNotification, outbox_id, with_for_update=True)
            if row is None:
                return
            exhausted = row.attempts >= self.max_attempts
            row.status = OutboxStatus.DEAD.value if exhausted else OutboxStatus.PENDING.value
            row.locked_at = None
            row.last_error = str(error)[:2_000]
            if not exhausted:
                delay = self.retry_base_seconds * (2 ** max(0, row.attempts - 1))
                row.available_at = now + timedelta(seconds=delay)

    async def _release(self, outbox_ids: list[str]) -> None:
        if not outbox_ids:
            return
        async with self.session_factory() as session, session.begin():
            await session.execute(
                update(OutboxNotification)
                .where(
                    OutboxNotification.id.in_(outbox_ids),
                    OutboxNotification.status == OutboxStatus.PROCESSING.value,
                )
                .values(status=OutboxStatus.PENDING.value, locked_at=None)
            )

    async def process_batch(self, *, now: datetime | None = None) -> int:
        claimed_at = now or utc_now()
        messages = await self._claim(claimed_at)
        for index, message in enumerate(messages):
            try:
                await self.adapter.send(message)
            except asyncio.CancelledError:
                await asyncio.shield(self._release([item.outbox_id for item in messages[index:]]))
                raise
            except Exception as exc:
                await self._mark_failed(message.outbox_id, exc, claimed_at)
                logger.warning(
                    "notification_delivery_failed",
                    outbox_id=message.outbox_id,
                    error=str(exc),
                )
            else:
                await self._mark_sent(message.outbox_id, claimed_at)
        return len(messages)
