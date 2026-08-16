from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.routes import resolve_metrics_period
from app.models import InboundEvent, Ticket
from tests.factories import customer_event, employee_event

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("external_id", " "), ("ticket_id", "\t"), ("customer_id", " "),
        ("channel", " "), ("direction", " "), ("external_id", "x" * 129),
        ("channel", "x" * 65),
    ],
)
async def test_customer_field_validation(client: AsyncClient, field: str, value: str) -> None:
    payload = customer_event(occurred_at=datetime.now(UTC))
    payload[field] = value
    assert (await client.post("/api/events", json=payload)).status_code == 422


async def test_validation_rejects_extra_enum_missing_and_malformed_json(
    client: AsyncClient,
) -> None:
    now = datetime.now(UTC)
    cases = []
    extra = customer_event(occurred_at=now)
    extra["extra"] = True
    cases.append(extra)
    enum = customer_event(occurred_at=now)
    enum["event_type"] = "other"
    cases.append(enum)
    missing = customer_event(occurred_at=now)
    del missing["text"]
    cases.append(missing)
    missing_time = customer_event(occurred_at=now)
    del missing_time["occurred_at"]
    cases.append(missing_time)
    customer_with_employee = customer_event(occurred_at=now)
    customer_with_employee["employee_id"] = "employee-7"
    cases.append(customer_with_employee)
    response_with_customer = employee_event(occurred_at=now)
    response_with_customer["customer_id"] = "customer-42"
    cases.append(response_with_customer)
    for payload in cases:
        assert (await client.post("/api/events", json=payload)).status_code == 422
    malformed = await client.post(
        "/api/events", content="{", headers={"content-type": "application/json"}
    )
    assert malformed.status_code == 422


async def test_openapi_exposes_discriminated_event_contract(client: AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()
    schema = document["paths"]["/api/events"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]

    assert schema["discriminator"]["propertyName"] == "event_type"
    assert len(schema["oneOf"]) == 2


def test_metrics_period_is_normalized_and_validated() -> None:
    end = datetime(2026, 1, 2, tzinfo=UTC)
    start, resolved_end = resolve_metrics_period(None, None, now=end)
    assert (start, resolved_end) == (end - timedelta(days=1), end)

    offset_start = datetime.fromisoformat("2026-01-01T03:00:00+03:00")
    start, resolved_end = resolve_metrics_period(offset_start, end)
    assert start == datetime(2026, 1, 1, tzinfo=UTC)
    assert resolved_end == end

    with pytest.raises(ValueError, match="earlier"):
        resolve_metrics_period(end, end)


async def test_identifiers_are_trimmed_but_message_text_is_preserved(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    payload = customer_event(occurred_at=datetime.now(UTC))
    payload.update(external_id=" e1 ", ticket_id=" t1 ", channel=" chat ", direction=" sales ")
    payload["text"] = "  meaningful whitespace  "
    assert (await client.post("/api/events", json=payload)).status_code == 202
    async with session_factory() as session:
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None
        assert (ticket.source_ticket_id, ticket.channel, ticket.direction) == (
            "t1",
            "chat",
            "sales",
        )
        assert ticket.message_text == "  meaningful whitespace  "


async def test_duplicate_must_have_identical_canonical_payload(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    payload = customer_event(occurred_at=datetime.now(UTC))
    first = await client.post("/api/events", json=payload)
    duplicate = await client.post("/api/events", json=payload)
    changed = dict(payload, direction="support")
    conflict = await client.post("/api/events", json=changed)
    other_ticket = await client.post("/api/events", json=dict(payload, ticket_id="other"))
    assert first.status_code == duplicate.status_code == 202
    assert duplicate.json()["duplicate"] is True
    assert conflict.status_code == other_ticket.status_code == 409
    async with session_factory() as session:
        assert await session.scalar(select(func.count(InboundEvent.id))) == 1
        assert await session.scalar(select(func.count(Ticket.id))) == 1


async def test_response_time_constraints_and_first_response_immutability(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    opened = datetime.now(UTC)
    await client.post("/api/events", json=customer_event(occurred_at=opened))
    early = await client.post(
        "/api/events", json=employee_event(occurred_at=opened - timedelta(microseconds=1))
    )
    assert early.status_code == 409
    exact = await client.post(
        "/api/events", json=employee_event(external_id="exact", occurred_at=opened)
    )
    assert exact.status_code == 202
    assert exact.json()["outcome"] == "closed"
    later = await client.post(
        "/api/events",
        json=employee_event(external_id="later", occurred_at=opened + timedelta(days=1)),
    )
    assert later.json()["outcome"] == "already_closed"
    async with session_factory() as session:
        ticket = await session.scalar(select(Ticket))
        assert ticket is not None and ticket.first_response_seconds == 0
        assert await session.scalar(select(func.count(InboundEvent.id))) == 3


async def test_ticket_total_sort_limit_filter_and_directions(client: AsyncClient) -> None:
    base = datetime.now(UTC)
    for index, direction in enumerate(["zeta", "alpha", "alpha"]):
        await client.post(
            "/api/events",
            json=customer_event(
                external_id=f"e{index}", ticket_id=f"t{index}",
                occurred_at=base + timedelta(seconds=index), direction=direction,
            ),
        )
    page = (await client.get("/api/tickets", params={"limit": 1})).json()
    assert page["total"] == 3 and len(page["items"]) == 1
    filtered = (await client.get("/api/tickets", params={"direction": "alpha"})).json()
    assert filtered["total"] == 2
    assert [x["source_ticket_id"] for x in filtered["items"]] == ["t1", "t2"]
    assert (await client.get("/api/directions")).json() == {"items": ["alpha", "zeta"]}


async def test_http_errors_date_validation_and_request_ids(client: AsyncClient) -> None:
    assert (await client.get("/missing")).status_code == 404
    for params in [
        {"from": "bad"},
        {"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
    ]:
        assert (await client.get("/api/metrics", params=params)).status_code == 422
    supplied = await client.get("/health", headers={"x-request-id": "trace-1"})
    generated = await client.get("/health")
    assert supplied.headers["x-request-id"] == "trace-1"
    assert generated.headers["x-request-id"]
