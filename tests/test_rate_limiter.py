from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.clock import FakeClock
from app.db import connect, tx_immediate
from app.models import utcnow
from app.services.rate_limiter import RateLimiter, next_reset
from tests.test_queue import engine


def test_reservation_atomic_claim_committed_before_network(engine):
    job = engine.enqueue(engine.make_product())
    limiter = RateLimiter(settings=engine.cfg, clock=engine.clock)
    def reserve():
        return limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", estimated_input_tokens=42)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve(), range(2)))
    assert sum(r.granted for r in results) == 1
    row = engine.row("jobs", job["id"])
    assert row["state"] == "running" and row["attempts"] == 1 and row["lease_until"]
    assert engine.scalar("SELECT COUNT(*) FROM api_attempts") == 1
    assert engine.scalar("SELECT estimated_input_tokens FROM api_attempts") == 42


def test_rpd_480_waiting_and_restart(engine):
    limiter = RateLimiter(settings=engine.cfg, clock=engine.clock)
    date = limiter.snapshot()["quota_date"]
    with tx_immediate(settings=engine.cfg) as conn:
        conn.executemany("INSERT INTO api_attempts(id,user_id,mode,project_label,model,started_at,quota_date,result_code) VALUES(?,?,?,?,?,?,?,'success')",
                         [(str(uuid4()), engine.actor["id"], "test_api", engine.cfg.GEMINI_PROJECT_LABEL, engine.cfg.GEMINI_MODEL, "2025-12-31T01:00:00.000000+00:00", date) for _ in range(479)])
    last_allowed = engine.enqueue(engine.make_product())
    worker = engine.worker()
    assert worker.run_once()
    engine.clock.advance(5)
    blocked = engine.enqueue(engine.make_product())
    worker.run_once()
    assert engine.row("jobs", last_allowed["id"])["state"] == "succeeded"
    waiting = engine.row("jobs", blocked["id"])
    assert waiting["state"] == "waiting_quota" and waiting["attempts"] == 0
    assert waiting["retry_at"] == limiter.snapshot()["next_reset_at"]
    fresh_settings = engine.cfg.model_copy()
    restarted = RateLimiter(settings=fresh_settings, clock=engine.clock)
    assert restarted.snapshot()["used_today"] == 480 and restarted.snapshot()["remaining_today"] == 0
    assert engine.worker().limiter.snapshot()["used_today"] == 480
    engine.clock.advance((next_reset(engine.clock.now_utc()) - engine.clock.now_utc()).total_seconds())
    assert worker.run_once()
    assert engine.row("jobs", blocked["id"])["state"] == "succeeded"
    assert restarted.snapshot()["used_today"] == 1


@pytest.mark.parametrize("instant,expected,hours", [
    ("2026-03-08T08:00:00+00:00", "2026-03-09T07:00:00+00:00", 23),
    ("2026-11-01T07:00:00+00:00", "2026-11-02T08:00:00+00:00", 25),
    ("2026-03-08T14:59:59+07:00", "2026-03-08T08:00:00+00:00", None),
    ("2026-11-01T13:59:59+07:00", "2026-11-01T07:00:00+00:00", None),
])
def test_pacific_calendar_midnight_dst_from_vietnam(instant, expected, hours):
    now = datetime.fromisoformat(instant)
    reset = next_reset(now)
    assert reset == datetime.fromisoformat(expected)
    if hours:
        assert (reset-now).total_seconds() == hours*3600


def test_runtime_limits_external_adjustment_and_tpm(engine):
    engine.setting("APP_RPM", 100000)
    engine.setting("APP_RPD", 100000)
    limiter = RateLimiter(settings=engine.cfg, clock=engine.clock)
    summary = limiter.snapshot()
    assert summary["app_rpm"] == engine.cfg.PROVIDER_RPM and summary["app_rpd"] == engine.cfg.PROVIDER_RPD
    engine.setting("external_used_adjustment", {summary["quota_date"]: 500})
    job = engine.enqueue(engine.make_product())
    denied = limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all")
    assert denied.reason == "rpd" and limiter.snapshot()["remaining_today"] == 0
    engine.setting("external_used_adjustment", {})
    engine.cfg.GEMINI_TPM_LIMIT = 100
    granted = limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", estimated_input_tokens=80)
    assert granted.granted
    engine.clock.advance(5)
    second = engine.enqueue(engine.make_product())
    denied = limiter.reserve(job_id=second["id"], user_id=engine.actor["id"], mode="generate_all", estimated_input_tokens=21)
    assert denied.reason == "tpm" and engine.scalar("SELECT COUNT(*) FROM api_attempts") == 1
    engine.clock.advance(55)
    assert limiter.reserve(job_id=second["id"], user_id=engine.actor["id"], mode="generate_all", estimated_input_tokens=21).granted


@pytest.mark.parametrize("key,value,reason", [("queue_paused",True,"paused"),("circuit_open",True,"circuit"),("backoff_until","2030-01-01T00:00:00.000000+00:00","backoff")])
def test_project_pause_before_attempt(engine,key,value,reason):
    engine.setting(key,value)
    job = engine.enqueue(engine.make_product())
    limiter = RateLimiter(settings=engine.cfg, clock=engine.clock)
    reservation = limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all")
    assert not reservation.granted and reservation.reason == reason
    assert engine.scalar("SELECT COUNT(*) FROM api_attempts") == 0


def test_rolling_rpm_when_interval_disabled(engine):
    engine.cfg.MIN_REQUEST_INTERVAL_SECONDS = 0
    limiter = RateLimiter(settings=engine.cfg, clock=engine.clock)
    for index in range(13):
        job = engine.enqueue(engine.make_product())
        reservation = limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all")
        assert reservation.granted == (index < 12)
    assert reservation.reason == "rpm" and limiter.snapshot()["rpm_used"] == 12
    engine.clock.advance(60)
    assert limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all").granted


def test_runtime_tpm_survives_new_limiter_instance(engine):
    engine.setting('gemini_tpm_limit',10)
    limiter=RateLimiter(settings=engine.cfg.model_copy(),clock=engine.clock)
    assert limiter.snapshot()['tpm_limit']==10
    job=engine.enqueue(engine.make_product())
    denied=limiter.reserve(job_id=job['id'],user_id=engine.actor['id'],mode='generate_all',estimated_input_tokens=11)
    assert denied.reason=='tpm' and not denied.granted


def test_five_users_share_single_concurrent_budget(engine,create_user):
    engine.cfg.MIN_REQUEST_INTERVAL_SECONDS=0
    engine.cfg.APP_RPM=3
    people=[engine.actor]+[create_user(username='concurrent-'+str(i)) for i in range(4)]
    jobs=[engine.enqueue(engine.make_product(owner=user),user=user) for user in people]
    def reserve(pair):
        user,job=pair
        return RateLimiter(settings=engine.cfg,clock=engine.clock).reserve(job_id=job['id'],user_id=user['id'],mode='generate_all')
    with ThreadPoolExecutor(max_workers=5) as pool:
        results=list(pool.map(reserve,zip(people,jobs)))
    assert sum(result.granted for result in results)==3
    assert engine.scalar('SELECT COUNT(*) FROM api_attempts')==3
