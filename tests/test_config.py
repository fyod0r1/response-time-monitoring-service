from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_log_level_is_normalized_and_validated() -> None:
    assert Settings(log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError):
        Settings(log_level="verbose")


def test_compose_forwards_every_documented_worker_setting() -> None:
    compose_path = Path(__file__).resolve().parents[1] / "compose.yaml"
    compose = compose_path.read_text(encoding="utf-8")
    for name in (
        "OUTBOX_RETRY_BASE_SECONDS",
        "OUTBOX_MAX_ATTEMPTS",
        "OUTBOX_LOCK_TIMEOUT_SECONDS",
        "WORKER_BATCH_SIZE",
    ):
        assert f"{name}: ${{{name}:-" in compose
