"""Task state machine definitions."""

from __future__ import annotations

STEP_ORDER = (
    "align", "emote_fetch", "make_ass", "burn",
    "split", "upload", "backup", "cleanup",
)

STATUSES = (
    "PENDING", "RUNNING", "RETRY_WAIT",
    "SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED",
)

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED"}

TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"RUNNING", "RETRY_WAIT", "CANCELLED", "SKIPPED", "FAILED"},
    "RUNNING": {"SUCCEEDED", "FAILED", "CANCELLED", "RETRY_WAIT", "SKIPPED"},
    "RETRY_WAIT": {"RUNNING", "PENDING", "CANCELLED", "FAILED", "SKIPPED"},
    "SUCCEEDED": set(),
    "FAILED": {"PENDING", "RETRY_WAIT", "CANCELLED"},
    "CANCELLED": {"PENDING", "RETRY_WAIT"},
    "SKIPPED": {"PENDING", "RUNNING"},
}


def can_transition(current: str, new: str) -> bool:
    return new in TRANSITIONS.get(str(current), set())


def validate_step(step: str) -> bool:
    return step in STEP_ORDER
