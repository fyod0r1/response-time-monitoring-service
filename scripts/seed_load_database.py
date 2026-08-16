from __future__ import annotations

import asyncio
import os

from sqlalchemy import func, select, text

from app.config import get_settings
from app.db import create_engine, create_session_factory
from app.models import InboundEvent, Ticket

EXPECTED_DATABASE = "response_load_test"


async def seed() -> None:
    count = int(os.environ.get("LOAD_SEED_COUNT", "50000"))
    if count < 1:
        raise ValueError("LOAD_SEED_COUNT must be positive")

    settings = get_settings()
    engine = create_engine(settings.database_url)
    if engine.url.database != EXPECTED_DATABASE:
        await engine.dispose()
        raise RuntimeError("Refusing to seed a database that is not the isolated load database")

    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session, session.begin():
            await session.execute(
                text(
                    "TRUNCATE notification_deliveries, outbox_notifications, sla_transitions, "
                    "tickets, inbound_events RESTART IDENTITY CASCADE"
                )
            )
            await session.execute(
                text(
                    """
                    INSERT INTO inbound_events (
                        id, external_id, event_type, source_ticket_id,
                        occurred_at, payload, processed_at
                    )
                    SELECT
                        'seed-event-row-' || value,
                        'seed-event-' || value,
                        'customer_message',
                        'seed-ticket-' || value,
                        now(),
                        json_build_object(
                            'external_id', 'seed-event-' || value,
                            'event_type', 'customer_message',
                            'ticket_id', 'seed-ticket-' || value,
                            'occurred_at', to_json(now()),
                            'customer_id', 'seed-customer-' || (value % 1000),
                            'channel', 'load-seed',
                            'direction', (ARRAY['sales', 'support', 'billing'])[(value % 3) + 1],
                            'text', 'Deterministic load seed'
                        ),
                        now()
                    FROM generate_series(1, :count) AS value
                    """
                ),
                {"count": count},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO tickets (
                        id, source_ticket_id, customer_id, channel, direction,
                        message_text, opened_at, status, created_at, updated_at
                    )
                    SELECT
                        'seed-ticket-row-' || value,
                        'seed-ticket-' || value,
                        'seed-customer-' || (value % 1000),
                        'load-seed',
                        (ARRAY['sales', 'support', 'billing'])[(value % 3) + 1],
                        'Deterministic load seed',
                        now(),
                        'normal',
                        now(),
                        now()
                    FROM generate_series(1, :count) AS value
                    """
                ),
                {"count": count},
            )

        async with session_factory() as session:
            events = await session.scalar(select(func.count(InboundEvent.id)))
            tickets = await session.scalar(select(func.count(Ticket.id)))
        if events != count or tickets != count:
            raise RuntimeError(
                "Load seed verification failed: "
                f"events={events}, tickets={tickets}, expected={count}"
            )
        print(f"Load database ready: events={events}, tickets={tickets}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
