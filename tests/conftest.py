from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db import Base, create_engine, create_session_factory
from app.main import create_app
from tests.postgres_fixtures import pg_client, pg_engine, pg_session_factory, pg_url  # noqa: F401


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--min-events-per-second", type=float, default=None)
    parser.addoption("--max-error-rate", type=float, default=0.0)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        warning_threshold_seconds=60,
        overdue_threshold_seconds=180,
        sla_scan_interval_seconds=0.05,
        outbox_poll_interval_seconds=0.01,
        environment="test",
    )


@pytest.fixture
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    value = create_engine(settings.database_url)
    async with value.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield value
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
