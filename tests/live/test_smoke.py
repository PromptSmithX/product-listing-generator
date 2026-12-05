"""OPT-IN ONLY: one real Gemini request, consumes one local/provider reservation.

Use a dedicated test DATA_DIR; never points at the operator's production DB.
RUN_LIVE_GEMINI=1 and GEMINI_API_KEY are both required. No automatic retries.
"""
import os
from contextlib import closing
from uuid import uuid4

import pytest

from app.auth import public_user
from app.clock import SystemClock
from app.config import Settings
from app.db import connect, migrate
from app.services.gemini import RealGeminiClient
from app.services.queue import Worker, enqueue_jobs


@pytest.mark.skipif(os.environ.get("RUN_LIVE_GEMINI") != "1" or not os.environ.get("GEMINI_API_KEY"), reason="Explicit live Gemini opt-in and key required; consumes ONE request")
def test_one_live_multimodal_request(tmp_path):
    settings = Settings.for_tests(DATA_DIR=tmp_path / "live-only", GEMINI_MOCK=False, GEMINI_API_KEY=os.environ["GEMINI_API_KEY"])
    migrate(settings)
    clock = SystemClock()
    with closing(connect(settings)) as conn:
        admin = public_user(conn.execute("SELECT * FROM users WHERE username='local'").fetchone())
    job = enqueue_jobs(product_ids=[], user=admin, mode="test_api", idempotency_key=uuid4().hex, settings=settings, clock=clock)[0]
    worker = Worker(settings=settings, gemini_client=RealGeminiClient(settings), clock=clock)
    assert worker.run_once()
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT count(*) FROM api_attempts").fetchone()[0] == 1
        result = conn.execute("SELECT state,error_code FROM jobs WHERE id=?", (job["id"],)).fetchone()
        assert result["state"] == "succeeded", result["error_code"]
