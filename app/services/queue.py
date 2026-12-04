"""T2 owns enqueue, persisted transitions and the single sequential worker."""
from typing import Any

from app.clock import Clock
from app.config import Settings
from app.models import JobMode
from app.services.gemini import GeminiClient


def enqueue_jobs(*, product_ids: list[str], user: dict[str, Any], mode: JobMode | str, idempotency_key: str, settings: Settings, clock: Clock, force: bool = False) -> list[dict[str, Any]]:
    """Check ownership (max 100), snapshot inputs, dedup active/idempotency, reuse
    approved exact-match cache as a new draft without quota; force explicitly confirmed.
    Return job rows with JSON decoded by route serializer.
    """
    raise NotImplementedError


def cancel_job(job_id: str, *, user: dict[str, Any], settings: Settings, clock: Clock) -> dict[str, Any]:
    """Cancel pending; in-flight retains attempt and sets discard_result, never refunds."""
    raise NotImplementedError


def retry_job(job_id: str, *, user: dict[str, Any], settings: Settings, clock: Clock) -> dict[str, Any]:
    """Explicit retry of failed/interrupted/review job; keep attempts and quota audit."""
    raise NotImplementedError


class Worker:
    def __init__(self, *, settings: Settings, gemini_client: GeminiClient, clock: Clock) -> None:
        """Inject provider/clock; startup marks old running jobs interrupted."""
        raise NotImplementedError

    def run_once(self) -> bool:
        """Promote eligible jobs, fair FIFO claim/reserve, dispatch outside tx, finalize
        with revision comparison; return whether work progressed. Never resend crash
        attempts automatically. Errors use spec §8, bounded retries, persisted retry_at.
        """
        raise NotImplementedError

    def start(self) -> None:
        """Start one background thread; do not block HTTP event loop."""
        raise NotImplementedError

    def stop(self) -> None:
        """Signal/join thread before releasing process lock; no second dispatcher."""
        raise NotImplementedError


def start_worker(*, settings: Settings, gemini_client: GeminiClient | None, clock: Clock) -> Worker:
    """Factory hook called only with process lock; choose fake iff GEMINI_MOCK."""
    raise NotImplementedError
