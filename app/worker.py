import asyncio
import signal
from collections.abc import Awaitable, Callable

import structlog

from app.config import get_settings
from app.db import create_engine, create_session_factory
from app.logging import configure_logging
from app.services.outbox import DatabaseNotificationAdapter, OutboxProcessor
from app.services.sla import SLAService

logger = structlog.get_logger()


async def run_iteration(
    sla_service: SLAService,
    outbox_processor: OutboxProcessor,
    *,
    loop_time: float,
    next_sla_scan: float,
    sla_scan_interval: float,
) -> tuple[float, int]:
    """Run one scheduling iteration; kept separate for deterministic tests."""
    if loop_time >= next_sla_scan:
        await sla_service.scan()
        next_sla_scan = loop_time + sla_scan_interval
    processed = await outbox_processor.process_batch()
    return next_sla_scan, processed


async def run_loop(
    sla_service: SLAService,
    outbox_processor: OutboxProcessor,
    stop_event: asyncio.Event,
    *,
    sla_scan_interval: float,
    poll_interval: float,
    clock: Callable[[], float] | None = None,
    wait: Callable[[float], Awaitable[None]] | None = None,
) -> None:
    loop = asyncio.get_running_loop()
    get_time = clock or loop.time

    async def default_wait(delay: float) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except TimeoutError:
            pass

    idle_wait = wait or default_wait
    next_sla_scan = 0.0
    consecutive_errors = 0
    while not stop_event.is_set():
        try:
            next_sla_scan, processed = await run_iteration(
                sla_service,
                outbox_processor,
                loop_time=get_time(),
                next_sla_scan=next_sla_scan,
                sla_scan_interval=sla_scan_interval,
            )
            consecutive_errors = 0
            if processed == 0:
                await idle_wait(poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            consecutive_errors += 1
            delay = min(poll_interval * (2 ** (consecutive_errors - 1)), 30.0)
            logger.warning("worker_iteration_failed", error=str(exc), retry_in_seconds=delay)
            await idle_wait(delay)


async def run_worker() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    sla_service = SLAService(
        session_factory,
        warning_seconds=settings.warning_threshold_seconds,
        overdue_seconds=settings.overdue_threshold_seconds,
        batch_size=settings.worker_batch_size,
    )
    outbox_processor = OutboxProcessor(
        session_factory,
        DatabaseNotificationAdapter(session_factory),
        max_attempts=settings.outbox_max_attempts,
        retry_base_seconds=settings.outbox_retry_base_seconds,
        lock_timeout_seconds=settings.outbox_lock_timeout_seconds,
        batch_size=settings.worker_batch_size,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("worker_started")
    try:
        await run_loop(
            sla_service,
            outbox_processor,
            stop_event,
            sla_scan_interval=settings.sla_scan_interval_seconds,
            poll_interval=settings.outbox_poll_interval_seconds,
        )
    finally:
        await engine.dispose()
        logger.info("worker_stopped")


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
