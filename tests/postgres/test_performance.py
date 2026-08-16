import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Ticket
from app.schemas import parse_inbound_event
from app.services.events import EventService
from tests.factories import customer_event

pytestmark = [pytest.mark.postgres, pytest.mark.performance]


async def test_event_ingestion_smoke_and_open_ticket_query_plan(
    pg_session_factory: async_sessionmaker[AsyncSession],
    request: pytest.FixtureRequest,
) -> None:
    started = time.perf_counter()
    latencies: list[float] = []
    errors = 0
    base = datetime.now(UTC)
    for index in range(250):
        payload = parse_inbound_event(
            customer_event(
                external_id=f"load-{index}", ticket_id=f"load-ticket-{index}",
                occurred_at=base + timedelta(microseconds=index),
            )
        )
        item_started = time.perf_counter()
        try:
            async with pg_session_factory() as session:
                await EventService(warning_seconds=60, overdue_seconds=180).process(
                    session, payload
                )
        except Exception:
            errors += 1
        latencies.append(time.perf_counter() - item_started)
    duration = time.perf_counter() - started
    rate = 250 / duration
    request.node.user_properties.append(("events_per_second", round(rate, 2)))
    ordered = sorted(latencies)
    for percentile in (50, 95, 99):
        value = ordered[min(len(ordered) - 1, int(len(ordered) * percentile / 100))]
        request.node.user_properties.append((f"p{percentile}_milliseconds", round(value * 1000, 2)))
    error_rate = errors / 250
    request.node.user_properties.append(("error_rate", error_rate))
    minimum_rate = request.config.getoption("--min-events-per-second")
    maximum_errors = request.config.getoption("--max-error-rate")
    if minimum_rate is not None:
        assert rate >= minimum_rate
    assert error_rate <= maximum_errors
    async with pg_session_factory() as session:
        inserted = await session.scalar(
            select(func.count(Ticket.id)).where(Ticket.source_ticket_id.like("load-ticket-%"))
        )
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = (
            await session.execute(
                text(
                    "EXPLAIN SELECT * FROM tickets "
                    "WHERE closed_at IS NULL AND direction = 'sales' "
                    "ORDER BY opened_at LIMIT 200"
                )
            )
        ).scalars().all()
    assert inserted == 250
    assert any("Index" in line for line in plan), plan
