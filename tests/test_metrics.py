from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.services.sla import SLAService
from tests.factories import customer_event, employee_event

pytestmark = pytest.mark.postgres


async def test_metrics_are_defined_for_empty_dataset(client: AsyncClient) -> None:
    response = await client.get("/api/metrics")
    assert response.status_code == 200
    assert response.json() | {"period_from": "ignored", "period_to": "ignored"} == {
        "period_from": "ignored",
        "period_to": "ignored",
        "created": 0,
        "answered": 0,
        "overdue": 0,
        "median_first_response_seconds": None,
    }


async def test_metrics_counts_and_median_on_fixed_dataset(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    await client.post(
        "/api/events",
        json=customer_event(
            external_id="c1", ticket_id="t1", occurred_at=start + timedelta(seconds=10)
        ),
    )
    await client.post(
        "/api/events",
        json=employee_event(
            external_id="r1", ticket_id="t1", occurred_at=start + timedelta(seconds=30)
        ),
    )
    await client.post(
        "/api/events",
        json=customer_event(
            external_id="c2", ticket_id="t2", occurred_at=start + timedelta(seconds=20)
        ),
    )
    await client.post(
        "/api/events",
        json=employee_event(
            external_id="r2", ticket_id="t2", occurred_at=start + timedelta(seconds=60)
        ),
    )
    await client.post(
        "/api/events",
        json=customer_event(
            external_id="c3", ticket_id="t3", occurred_at=start + timedelta(seconds=30)
        ),
    )
    await client.post(
        "/api/events",
        json=employee_event(
            external_id="r3", ticket_id="t3", occurred_at=start + timedelta(seconds=130)
        ),
    )
    await client.post(
        "/api/events",
        json=customer_event(
            external_id="c4", ticket_id="t4", occurred_at=start + timedelta(seconds=30)
        ),
    )
    sla = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    await sla.scan(now=start + timedelta(seconds=250))

    response = await client.get(
        "/api/metrics",
        params={
            "from": start.isoformat(),
            "to": (start + timedelta(seconds=300)).isoformat(),
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "period_from": "2026-01-01T00:00:00Z",
        "period_to": "2026-01-01T00:05:00Z",
        "created": 4,
        "answered": 3,
        "overdue": 1,
        "median_first_response_seconds": 40.0,
    }

    await client.post(
        "/api/events",
        json=customer_event(
            external_id="c5", ticket_id="t5", occurred_at=start + timedelta(seconds=40)
        ),
    )
    await client.post(
        "/api/events",
        json=employee_event(
            external_id="r5", ticket_id="t5", occurred_at=start + timedelta(seconds=200)
        ),
    )
    even_response = await client.get(
        "/api/metrics",
        params={
            "from": start.isoformat(),
            "to": (start + timedelta(seconds=300)).isoformat(),
        },
    )
    assert even_response.json()["median_first_response_seconds"] == 70.0


async def test_metrics_use_inclusive_from_and_exclusive_to_boundaries(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    start = datetime(2026, 2, 1, tzinfo=UTC)
    end = start + timedelta(seconds=300)

    events = [
        customer_event(external_id="created-from", ticket_id="created-from", occurred_at=start),
        customer_event(external_id="created-to", ticket_id="created-to", occurred_at=end),
        customer_event(
            external_id="answered-from-customer",
            ticket_id="answered-from",
            occurred_at=start - timedelta(seconds=10),
        ),
        employee_event(
            external_id="answered-from-response", ticket_id="answered-from", occurred_at=start
        ),
        customer_event(
            external_id="answered-to-customer",
            ticket_id="answered-to",
            occurred_at=end - timedelta(seconds=10),
        ),
        employee_event(
            external_id="answered-to-response", ticket_id="answered-to", occurred_at=end
        ),
        customer_event(
            external_id="overdue-from",
            ticket_id="overdue-from",
            occurred_at=start - timedelta(seconds=200),
        ),
    ]
    for event in events:
        assert (await client.post("/api/events", json=event)).status_code == 202

    sla = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
    )
    await sla.scan(now=start)
    assert (
        await client.post(
            "/api/events",
            json=customer_event(
                external_id="overdue-to",
                ticket_id="overdue-to",
                occurred_at=end - timedelta(seconds=200),
            ),
        )
    ).status_code == 202
    await sla.scan(now=end)

    response = await client.get(
        "/api/metrics", params={"from": start.isoformat(), "to": end.isoformat()}
    )
    assert response.status_code == 200
    assert response.json() == {
        "period_from": "2026-02-01T00:00:00Z",
        "period_to": "2026-02-01T00:05:00Z",
        "created": 3,
        "answered": 1,
        "overdue": 1,
        "median_first_response_seconds": 10.0,
    }
