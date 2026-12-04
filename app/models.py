"""Shared state vocabulary and SQLite row helpers (JSON stays explicit)."""
from datetime import datetime, timezone
from enum import StrEnum
from sqlite3 import Row
from typing import Any, Iterable

from app.clock import Clock, SystemClock


class JobState(StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    needs_review = "needs_review"
    retry_wait = "retry_wait"
    waiting_quota = "waiting_quota"
    interrupted = "interrupted"
    canceled = "canceled"


ACTIVE_JOB_STATES = (JobState.queued, JobState.running, JobState.retry_wait, JobState.waiting_quota)


class ApprovalState(StrEnum):
    draft = "draft"
    needs_review = "needs_review"
    approved = "approved"
    rejected = "rejected"


class JobMode(StrEnum):
    generate_all = "generate_all"
    refresh_from_title = "refresh_from_title"
    test_api = "test_api"


class Role(StrEnum):
    admin = "admin"
    staff = "staff"


def utcnow(clock: Clock | None = None) -> str:
    """Canonical UTC ISO-8601 text with fixed microseconds and +00:00 offset."""
    return (clock or SystemClock()).now_utc().astimezone(timezone.utc).isoformat(timespec="microseconds")


def row_to_dict(row: Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: Iterable[Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def parse_utc(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp must include UTC offset")
    return result.astimezone(timezone.utc)
