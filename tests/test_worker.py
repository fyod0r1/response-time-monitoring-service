import asyncio
from types import SimpleNamespace

import pytest

from app import worker


class FakeSLA:
    def __init__(self, *, fail: int = 0) -> None:
        self.calls = 0
        self.fail = fail

    async def scan(self) -> int:
        self.calls += 1
        if self.calls <= self.fail:
            raise ConnectionError("temporary db failure")
        return 0


class FakeOutbox:
    def __init__(self, values: list[int] | None = None) -> None:
        self.values = values or [0]
        self.calls = 0

    async def process_batch(self) -> int:
        value = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return value


async def test_iteration_schedules_scan_and_skips_until_due() -> None:
    sla, outbox = FakeSLA(), FakeOutbox([2, 0])
    next_scan, processed = await worker.run_iteration(
        sla, outbox, loop_time=10, next_sla_scan=0, sla_scan_interval=5  # type: ignore[arg-type]
    )
    assert (next_scan, processed, sla.calls) == (15, 2, 1)
    next_scan, processed = await worker.run_iteration(
        sla, outbox, loop_time=11, next_sla_scan=next_scan, sla_scan_interval=5  # type: ignore[arg-type]
    )
    assert (next_scan, processed, sla.calls) == (15, 0, 1)


async def test_loop_backs_off_recovers_and_stops() -> None:
    stop = asyncio.Event()
    waits: list[float] = []
    times = iter([0.0, 1.0, 2.0])

    async def wait(delay: float) -> None:
        waits.append(delay)
        if len(waits) == 2:
            stop.set()

    await worker.run_loop(
        FakeSLA(fail=1), FakeOutbox(), stop,  # type: ignore[arg-type]
        sla_scan_interval=10, poll_interval=0.5,
        clock=lambda: next(times), wait=wait,
    )
    assert waits == [0.5, 0.5]


async def test_loop_propagates_cancellation() -> None:
    class Cancelled(FakeSLA):
        async def scan(self) -> int:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await worker.run_loop(
            Cancelled(), FakeOutbox(), asyncio.Event(),  # type: ignore[arg-type]
            sla_scan_interval=1, poll_interval=0.01,
        )


async def test_run_worker_constructs_services_and_disposes_engine(monkeypatch) -> None:
    disposed = False

    class Engine:
        async def dispose(self) -> None:
            nonlocal disposed
            disposed = True

    async def fake_loop(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(
        log_level="INFO", database_url="postgresql+asyncpg://test:test@db/test",
        warning_threshold_seconds=60,
        overdue_threshold_seconds=180, worker_batch_size=2, outbox_max_attempts=3,
        outbox_retry_base_seconds=1, outbox_lock_timeout_seconds=10,
        sla_scan_interval_seconds=1, outbox_poll_interval_seconds=1,
    ))
    monkeypatch.setattr(worker, "create_engine", lambda url: Engine())
    monkeypatch.setattr(worker, "create_session_factory", lambda engine: object())
    monkeypatch.setattr(worker, "SLAService", lambda *args, **kwargs: object())
    monkeypatch.setattr(worker, "DatabaseNotificationAdapter", lambda *args: object())
    monkeypatch.setattr(worker, "OutboxProcessor", lambda *args, **kwargs: object())
    monkeypatch.setattr(worker, "run_loop", fake_loop)
    await worker.run_worker()
    assert disposed


def test_main_runs_worker(monkeypatch) -> None:
    received = None

    def fake_run(coro) -> None:
        nonlocal received
        received = coro
        coro.close()

    monkeypatch.setattr(asyncio, "run", fake_run)
    worker.main()
    assert received is not None
