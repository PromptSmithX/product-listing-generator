"""T2 owns durable global attempt reservations; no network inside transactions."""
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.clock import Clock
from app.config import Settings
from app.models import JobMode


@dataclass(frozen=True)
class Reservation:
    granted: bool
    attempt_id: str | None = None
    reason: str | None = None
    retry_at: str | None = None


def next_reset(now: datetime, timezone_name: str = "America/Los_Angeles") -> datetime:
    """Next Pacific calendar midnight as aware UTC datetime, including DST."""
    raise NotImplementedError


class RateLimiter:
    def __init__(self, *, settings: Settings, clock: Clock) -> None:
        """Use one provider-project/model budget persisted in api_attempts."""
        raise NotImplementedError

    def reserve(self, *, job_id: str, user_id: str, mode: JobMode | str, estimated_input_tokens: int = 0) -> Reservation:
        """BEGIN IMMEDIATE checks pause/circuit/backoff, RPM/interval/RPD/user/TPM;
        atomically claim job, set lease, insert attempt and commit before dispatch.
        Denial never inserts an attempt; reason is paused/circuit/backoff/rpm/rpd/user_cap/tpm.
        """
        raise NotImplementedError

    def snapshot(self, *, user_id: str | None = None) -> dict[str, Any]:
        """Local estimate, external adjustment, reset UTC/Pacific, queue & pause state."""
        raise NotImplementedError
