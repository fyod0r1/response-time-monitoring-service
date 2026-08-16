from __future__ import annotations

import asyncio
import json

from sqlalchemy import func, select

from app.config import get_settings
from app.db import create_engine, create_session_factory
from app.models import InboundEvent, Ticket

EXPECTED_DATABASE = "response_load_test"


async def verify() -> None:
    engine = create_engine(get_settings().database_url)
    if engine.url.database != EXPECTED_DATABASE:
        await engine.dispose()
        raise RuntimeError("Refusing to inspect a database that is not the isolated load database")
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            events = await session.scalar(
                select(func.count(InboundEvent.id)).where(
                    InboundEvent.external_id.like("load-event-%")
                )
            )
            tickets = await session.scalar(
                select(func.count(Ticket.id)).where(Ticket.source_ticket_id.like("load-ticket-%"))
            )
        result = {"load_events": events or 0, "load_tickets": tickets or 0}
        if not result["load_events"] or result["load_events"] != result["load_tickets"]:
            raise RuntimeError(f"Load database correctness check failed: {result}")
        print(json.dumps(result, sort_keys=True))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(verify())
