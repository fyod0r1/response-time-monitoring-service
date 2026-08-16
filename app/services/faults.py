from collections.abc import Callable
from enum import StrEnum


class FailurePoint(StrEnum):
    AFTER_EVENT_INSERT = "after_event_insert"
    AFTER_SLA_TRANSITION = "after_sla_transition"


FaultInjector = Callable[[FailurePoint], None]


def ignore_failure(_: FailurePoint) -> None:
    pass
