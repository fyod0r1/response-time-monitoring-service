import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

# Docker Desktop on Windows may not publish Ryuk's control port reliably. The
# fixture owns the container context and therefore still performs deterministic cleanup.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

from testcontainers.community.postgres import PostgresContainer  # noqa: E402

from app.config import Settings
from app.db import create_engine, create_session_factory
from app.main import create_app


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    with PostgresContainer(
        "postgres:17-alpine", username="test", password="test", dbname="response_test"
    ) as postgres:
        host = postgres.get_container_host_ip()
        port = postgres.get_exposed_port(5432)
        url = f"postgresql+asyncpg://test:test@{host}:{port}/response_test"
        environment = os.environ.copy()
        environment["DATABASE_URL"] = url
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env=environment,
        )
        yield url


@pytest.fixture
async def pg_engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(pg_url)
    yield engine
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE notification_deliveries, outbox_notifications, sla_transitions, "
                "tickets, inbound_events RESTART IDENTITY CASCADE"
            )
        )
    await engine.dispose()


@pytest.fixture
def pg_session_factory(pg_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(pg_engine)


@pytest.fixture
async def pg_client(pg_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    settings = Settings(
        database_url="postgresql+asyncpg://fixture-managed",
        warning_threshold_seconds=60,
        overdue_threshold_seconds=180,
        environment="test",
    )
    app = create_app(settings, pg_engine)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
