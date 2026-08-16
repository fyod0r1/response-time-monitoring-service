import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db import create_engine, create_session_factory
from app.main import create_app

# The fixture owns the container lifecycle, so disabling Ryuk is safe and avoids
# unreliable control-port publishing on Docker Desktop for Windows.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

TEST_DATABASE_NAME = "response_test"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--min-events-per-second", type=float, default=None)
    parser.addoption("--max-error-rate", type=float, default=0.0)


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        "postgres:17-alpine", username="test", password="test", dbname=TEST_DATABASE_NAME
    ) as postgres:
        host = postgres.get_container_host_ip()
        port = postgres.get_exposed_port(5432)
        url = f"postgresql+asyncpg://test:test@{host}:{port}/{TEST_DATABASE_NAME}"
        environment = os.environ.copy()
        environment["DATABASE_URL"] = url
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env=environment,
        )
        yield url


@pytest.fixture
def settings(pg_url: str) -> Settings:
    return Settings(
        database_url=pg_url,
        warning_threshold_seconds=60,
        overdue_threshold_seconds=180,
        sla_scan_interval_seconds=0.05,
        outbox_poll_interval_seconds=0.01,
        environment="test",
    )


@pytest.fixture
async def engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    value = create_engine(pg_url)
    if value.url.drivername != "postgresql+asyncpg" or value.url.database != TEST_DATABASE_NAME:
        await value.dispose()
        raise RuntimeError("Refusing to run database tests against a non-test database")
    try:
        yield value
    finally:
        async with value.begin() as connection:
            await connection.execute(
                text(
                    "TRUNCATE notification_deliveries, outbox_notifications, sla_transitions, "
                    "tickets, inbound_events RESTART IDENTITY CASCADE"
                )
            )
        await value.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    app = create_app(settings, engine)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
            yield value


# Compatibility aliases keep the PostgreSQL-specific tests readable while all
# database-backed tests share the same isolated infrastructure.
@pytest.fixture
def pg_engine(engine: AsyncEngine) -> AsyncEngine:
    return engine


@pytest.fixture
def pg_session_factory(
    session_factory: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    return session_factory


@pytest.fixture
async def pg_client(client: AsyncClient) -> AsyncIterator[AsyncClient]:
    yield client
