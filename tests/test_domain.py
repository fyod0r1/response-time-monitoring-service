from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.domain import SLAStatus, calculate_sla_status, thresholds_crossed, waiting_seconds


def test_sla_boundaries_are_strict() -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)

    assert (
        calculate_sla_status(
            opened, opened + timedelta(seconds=60), warning_seconds=60, overdue_seconds=180
        )
        is SLAStatus.NORMAL
    )
    assert (
        calculate_sla_status(
            opened,
            opened + timedelta(seconds=60, microseconds=1),
            warning_seconds=60,
            overdue_seconds=180,
        )
        is SLAStatus.WARNING
    )
    assert (
        calculate_sla_status(
            opened, opened + timedelta(seconds=180), warning_seconds=60, overdue_seconds=180
        )
        is SLAStatus.WARNING
    )
    assert (
        calculate_sla_status(
            opened,
            opened + timedelta(seconds=180, microseconds=1),
            warning_seconds=60,
            overdue_seconds=180,
        )
        is SLAStatus.OVERDUE
    )


def test_direct_overdue_transition_preserves_both_thresholds() -> None:
    assert thresholds_crossed(SLAStatus.NORMAL, SLAStatus.OVERDUE) == [
        SLAStatus.WARNING,
        SLAStatus.OVERDUE,
    ]
    assert thresholds_crossed(SLAStatus.NORMAL, SLAStatus.WARNING) == [SLAStatus.WARNING]
    assert thresholds_crossed(SLAStatus.WARNING, SLAStatus.OVERDUE) == [SLAStatus.OVERDUE]
    assert thresholds_crossed(SLAStatus.WARNING, SLAStatus.WARNING) == []
    assert thresholds_crossed(SLAStatus.OVERDUE, SLAStatus.WARNING) == []


@given(st.integers(min_value=-10_000, max_value=10_000))
def test_waiting_time_is_never_negative(elapsed: int) -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    assert waiting_seconds(opened, opened + timedelta(seconds=elapsed)) >= 0


def test_waiting_time_reports_elapsed_whole_seconds_and_clamps_future_opening() -> None:
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    assert waiting_seconds(opened, opened + timedelta(seconds=17, microseconds=900_000)) == 17
    assert waiting_seconds(opened, opened - timedelta(seconds=1)) == 0


@given(st.integers(min_value=0, max_value=100_000), st.integers(min_value=1, max_value=999))
def test_sla_status_is_monotonic(elapsed: int, warning: int) -> None:
    overdue = warning + 1_000
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    first = calculate_sla_status(
        opened, opened + timedelta(seconds=elapsed),
        warning_seconds=warning, overdue_seconds=overdue,
    )
    second = calculate_sla_status(
        opened, opened + timedelta(seconds=elapsed + 1),
        warning_seconds=warning, overdue_seconds=overdue,
    )
    order = [SLAStatus.NORMAL, SLAStatus.WARNING, SLAStatus.OVERDUE]
    assert order.index(second) >= order.index(first)
