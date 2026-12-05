"""Offline multi-key quotas, failover, persistence and secret boundaries."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from threading import Event

import pytest
from dotenv import dotenv_values
from pydantic import SecretStr

from app.config import Settings
from app.db import connect, tx_immediate
from app.main import create_app
from app.models import parse_utc
from app.services.gemini import FakeGeminiClient, GeminiError
from app.services.key_pool import KeyPool, key_id
from app.services.queue import Worker
from app.services.rate_limiter import RateLimiter, next_reset
from tests.test_queue import engine

A = "offline-key-A-1234567890abcdef"
B = "offline-key-B-1234567890abcdef"
C = "offline-key-C-1234567890abcdef"


def configure(engine, scripts=None):
    engine.cfg.GEMINI_API_KEYS = SecretStr(A + "," + B)
    clients = {A: FakeGeminiClient((scripts or {}).get(A, [])), B: FakeGeminiClient((scripts or {}).get(B, []))}
    pool = KeyPool(engine.cfg, client_factory=clients.__getitem__)
    return pool, clients, Worker(settings=engine.cfg, clock=engine.clock, pool=pool)


def attempts(engine):
    with closing(connect(engine.cfg)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM api_attempts ORDER BY started_at,rowid")]


def test_config_split_dedupe_and_legacy_merge():
    cfg = Settings.for_tests(GEMINI_API_KEYS=f" {A},\n{B}\r\n, {A}, ", GEMINI_API_KEY=f" {C} ")
    assert cfg.api_keys() == [A, B, C]
    cfg.GEMINI_API_KEY = SecretStr(B)
    assert cfg.api_keys() == [A, B]
    assert "GEMINI_API_KEYS" not in repr(cfg)
    assert "GEMINI_API_KEY" not in cfg.model_dump()
    assert "GEMINI_API_KEYS" not in cfg.model_dump()
    assert all(k not in cfg.model_dump_json() + repr(cfg) for k in (A, B, C))
    assert key_id(A) == "key:" + hashlib.sha256(A.encode()).hexdigest()[:12]


def test_mock_pool_one_client_for_each_key_and_synthetic_empty(settings):
    empty = KeyPool(settings)
    assert empty.ids() == ["key:mock"] and empty.last4("key:mock") is None
    empty.reload([A, B])
    assert empty.ids() == [key_id(A), key_id(B)]
    assert isinstance(empty.client(key_id(A)), FakeGeminiClient)
    assert empty.client(key_id(A)) is not empty.client(key_id(B))
    assert empty.last4(key_id(A)) == A[-4:]


def test_real_pool_no_keys_needs_no_client_or_network(settings):
    cfg = settings.model_copy(update={"GEMINI_MOCK": False})
    assert KeyPool(cfg, client_factory=lambda _: pytest.fail("No key must create no client")).ids() == []


def test_round_robin_and_per_key_interval(engine):
    pool, clients, worker = configure(engine)
    for _ in range(4):
        engine.enqueue(engine.make_product())
    assert worker.run_once() and worker.run_once()
    assert not worker.run_once()  # Both keys now have an interval deadline.
    engine.clock.advance(5)
    assert worker.run_once() and worker.run_once()
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)] * 2
    snapshot = worker.limiter.snapshot()
    assert snapshot["used_today"] == 4 and snapshot["app_rpd"] == engine.cfg.APP_RPD * 2
    assert snapshot["app_rpm"] == engine.cfg.APP_RPM * 2
    assert [k["used_today"] for k in snapshot["keys"]] == [2, 2]
    assert snapshot["keys"][0]["last4"] == A[-4:]


@pytest.mark.parametrize("kind", ["rate_rpm", "rate_unknown", "rate_rpd", "auth"])
def test_key_failure_switches_same_job_and_refunds_only_retry_budget(engine, kind):
    pool, clients, worker = configure(engine, {A: [GeminiError(kind, retry_after_seconds=90)]})
    job = engine.enqueue(engine.make_product())
    assert worker.run_once()
    pending = engine.row("jobs", job["id"])
    assert pending["state"] == "retry_wait" and pending["attempts"] == 0
    assert (parse_utc(pending["retry_at"]) - engine.clock.now_utc()).total_seconds() == 1
    assert not worker.limiter.snapshot()["queue_paused"]
    assert worker.limiter.snapshot()["backoff_until"] is None
    engine.clock.advance(1)
    assert worker.run_once()
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)]
    assert engine.row("jobs", job["id"])["state"] == "succeeded"
    assert engine.row("jobs", job["id"])["attempts"] == 1
    assert len(clients[B].calls) == 1


def test_429_next_job_uses_other_key_immediately(engine):
    pool, clients, worker = configure(engine, {A: [GeminiError("rate_rpm", retry_after_seconds=90)]})
    engine.enqueue(engine.make_product())
    worker.run_once()
    engine.enqueue(engine.make_product())
    assert worker.run_once()  # New job can use B even before A's retry is due.
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)]


@pytest.mark.parametrize("provider", [False, True])
def test_all_keys_daily_exhausted_wait_until_reset(engine, provider):
    scripts = {A: [GeminiError("rate_rpd")], B: [GeminiError("rate_rpd")]} if provider else None
    pool, clients, worker = configure(engine, scripts)
    if not provider:
        engine.setting("APP_RPD", 1)
        for _ in range(2):
            engine.enqueue(engine.make_product())
            assert worker.run_once()
        engine.clock.advance(5)
    job = engine.enqueue(engine.make_product())
    assert worker.run_once()
    if provider:
        engine.clock.advance(1)
        assert worker.run_once()
    row = engine.row("jobs", job["id"])
    assert row["state"] == "waiting_quota"
    assert parse_utc(row["retry_at"]) == next_reset(engine.clock.now_utc())
    assert not worker.limiter.snapshot()["queue_paused"]
    assert not worker.run_once()
    engine.clock.advance((next_reset(engine.clock.now_utc()) - engine.clock.now_utc()).total_seconds())
    assert worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "succeeded"


def test_auth_only_pauses_after_every_key_disabled_and_reset_recovers(engine):
    pool, clients, worker = configure(engine, {A: [GeminiError("auth")], B: [GeminiError("auth")]})
    job = engine.enqueue(engine.make_product())
    worker.run_once()
    assert not worker.limiter.snapshot()["queue_paused"]
    engine.clock.advance(1)
    worker.run_once()
    assert worker.limiter.snapshot()["queue_paused"]
    assert all(k["state"] == "disabled" for k in worker.limiter.snapshot()["keys"])
    assert engine.row("jobs", job["id"])["attempts"] == 0
    pool.reset(key_id(A))
    assert not worker.limiter.snapshot()["queue_paused"]
    assert worker.limiter.snapshot()["keys"][0]["state"] == "ready"
    assert worker.limiter.snapshot()["keys"][1]["state"] == "disabled"


def test_reload_and_ingest_reenable_only_submitted_disabled_keys(engine, tmp_path):
    pool, _, worker = configure(engine)
    pool.env_path = tmp_path / ".env"
    engine.setting("key_state", {key_id(A): {"disabled": True, "reason": "auth"}, key_id(B): {"disabled": True, "reason": "auth"}})
    pool.ingest_text(A)
    assert [k["state"] for k in worker.limiter.snapshot()["keys"]] == ["ready", "disabled"]
    pool.reload([A, B])
    assert [k["state"] for k in worker.limiter.snapshot()["keys"]] == ["ready", "ready"]
    deadline = (engine.clock.now_utc() + timedelta(seconds=120)).isoformat()
    engine.setting("key_state", {key_id(A): {"blocked_until": deadline, "reason": "rate_rpm"}})
    pool.reload([A, B])
    assert worker.limiter.snapshot()["keys"][0]["state"] == "blocked"


def test_all_disabled_no_keys_and_empty_real_pool_leave_job_queued(engine):
    pool, _, worker = configure(engine)
    engine.setting("key_state", {ident: {"disabled": True} for ident in pool.ids()})
    job = engine.enqueue(engine.make_product())
    assert not worker.run_once()
    assert worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids()).reason == "no_keys"
    engine.cfg.GEMINI_MOCK = False
    pool.reload([])
    engine.cfg.GEMINI_MOCK = True  # Keep the existing isolated fixture database.
    assert not worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "queued"
    assert attempts(engine) == []


def test_earliest_ready_deadline_across_keys_and_daily_mixed_with_backoff(engine):
    pool, _, worker = configure(engine)
    now = engine.clock.now_utc()
    engine.setting("key_state", {key_id(A): {"blocked_until": (now + timedelta(seconds=90)).isoformat(), "reason": "rate_rpm"},
                                key_id(B): {"blocked_until": (now + timedelta(seconds=20)).isoformat(), "reason": "rate_rpm"}})
    job = engine.enqueue(engine.make_product())
    result = worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids())
    assert result.reason == "backoff" and parse_utc(result.retry_at) == now + timedelta(seconds=20)
    engine.setting("key_state", {key_id(A): {"blocked_until": next_reset(now).isoformat(), "reason": "rate_rpd"},
                                key_id(B): {"blocked_until": (now + timedelta(seconds=20)).isoformat(), "reason": "rate_rpm"}})
    result = worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids())
    assert result.reason == "backoff" and parse_utc(result.retry_at) == now + timedelta(seconds=20)


def test_key_failures_can_exceed_content_budget_within_total_cap(engine):
    pool, clients, worker = configure(engine, {A: [GeminiError("rate_rpm")] * 2, B: [GeminiError("rate_rpm")] * 2})
    job = engine.enqueue(engine.make_product())
    for _ in range(5):
        assert worker.run_once()
        engine.clock.advance(60)
    assert len(attempts(engine)) == 5
    assert engine.row("jobs", job["id"])["attempts"] == 1
    assert engine.row("jobs", job["id"])["state"] == "succeeded"


def test_user_daily_cap_is_global_across_keys(engine):
    pool, _, worker = configure(engine)
    engine.setting("per_user_daily_cap", 2)
    for _ in range(2):
        engine.enqueue(engine.make_product())
        assert worker.run_once()
    job = engine.enqueue(engine.make_product())
    assert worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "waiting_quota"
    assert engine.row("jobs", job["id"])["error_code"] == "user_cap"
    assert worker.limiter.snapshot(user_id=engine.actor["id"])["user_used_today"] == 2


def test_ingest_counts_persists_and_merges_legacy(settings, tmp_path):
    settings.GEMINI_API_KEY = SecretStr(A)
    pool = KeyPool(settings)
    pool.env_path = tmp_path / ".env"
    pool.env_path.write_text("# preserve\nGEMINI_API_KEY='" + A + "'\nOTHER=untouched\n", encoding="utf-8")
    result = pool.ingest_text(f"# comment\n {A} , {B}\n{B}\nshort\ninvalid token with spaces 1234567\n\n{C} # suffix\n")
    assert result == {"added": 2, "duplicates": 2, "invalid": 2, "total": 3}
    values = dotenv_values(pool.env_path)
    assert values["GEMINI_API_KEYS"] == ",".join([A, B, C])
    assert values["GEMINI_API_KEY"] == "" and values["OTHER"] == "untouched"
    assert settings.api_keys() == [A, B, C]
    assert not list(tmp_path.glob(".env-*.tmp"))


def test_admin_keys_secret_boundary_and_audit(admin_client, app, settings, tmp_path, caplog):
    app.state.env_path = tmp_path / ".env"
    response = admin_client.post("/api/keys/ingest", json={"text": f"{A}\n{B}\n{A}\nshort"})
    assert response.json() == {"added": 2, "duplicates": 1, "invalid": 1, "total": 2}
    public = admin_client.get("/api/keys").json()
    assert public["count"] == 2 and public["keys"][0] == {"id": key_id(A), "last4": A[-4:], "state": "ready", "used_today": 0, "blocked_until": None, "daily_exhausted": False}
    worker = Worker(settings=settings, clock=app.state.clock, pool=app.state.key_pool)
    worker.pool.client(key_id(A)).push(GeminiError("auth", detail="Invalid token " + A))
    from app.services.queue import enqueue_jobs
    enqueue_jobs(product_ids=[], user=admin_client.get("/api/auth/me").json()["user"], mode="test_api", idempotency_key="secret-boundary", settings=settings, clock=app.state.clock)
    assert worker.run_once()
    assert admin_client.post(f"/api/keys/{key_id(A)}/reset", json={}).status_code == 200
    assert admin_client.delete(f"/api/keys/{key_id(B)}").json()["count"] == 1
    assert admin_client.delete("/api/keys/key:missing").status_code == 404
    assert admin_client.post("/api/keys/key:missing/reset").status_code == 404
    texts = [caplog.text]
    for endpoint in ("/api/keys", "/api/quota", "/api/jobs"):
        texts.append(admin_client.get(endpoint).text)
    with closing(connect(settings)) as conn:
        texts.append("\n".join(conn.iterdump()))  # Every table, not just audit/runtime.
        audits = conn.execute("SELECT sanitized_details_json FROM audit_logs WHERE action LIKE 'apikey.%'").fetchall()
        assert all(A[-4:] not in r[0] for r in audits)
    assert all(key not in "\n".join(texts) for key in (A, B))
    assert "[REDACTED]" in "\n".join(texts)


def test_atomic_hot_swap_pins_inflight_client(engine, tmp_path):
    entered, release = Event(), Event()
    class BlockingFake(FakeGeminiClient):
        def generate(self, **kwargs):
            entered.set()
            assert release.wait(5)
            return super().generate(**kwargs)
    engine.cfg.GEMINI_API_KEYS = SecretStr(A)
    old = BlockingFake()
    pool = KeyPool(engine.cfg, client_factory=lambda raw: old if raw == A else FakeGeminiClient())
    pool.env_path = tmp_path / ".env"
    worker = Worker(settings=engine.cfg, clock=engine.clock, pool=pool)
    job = engine.enqueue(engine.make_product())
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(worker.run_once)
        try:
            assert entered.wait(5)
            pool.replace([B])
            assert pool.ids() == [key_id(B)]
        finally:
            release.set()
        assert future.result(timeout=5)
    assert engine.row("jobs", job["id"])["state"] == "succeeded"
    engine.enqueue(engine.make_product())
    assert worker.run_once()
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)]


def test_per_key_tpm_and_rpm_are_independent(engine):
    pool, _, worker = configure(engine)
    engine.cfg.MIN_REQUEST_INTERVAL_SECONDS = 0
    engine.cfg.APP_RPM = 1
    engine.cfg.GEMINI_TPM_LIMIT = 100
    for _ in range(2):
        job = engine.enqueue(engine.make_product())
        result = worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids(), estimated_input_tokens=80)
        assert result.granted
    job = engine.enqueue(engine.make_product())
    denied = worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids(), estimated_input_tokens=21)
    assert not denied.granted and denied.reason == "rpm"
    engine.cfg.APP_RPM = 12
    denied = worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids(), estimated_input_tokens=21)
    assert not denied.granted and denied.reason == "tpm"
    engine.clock.advance(60)
    assert worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids(), estimated_input_tokens=21).granted


def test_concurrent_reservations_share_per_key_budget_and_pointer(engine):
    pool, _, worker = configure(engine)
    engine.cfg.MIN_REQUEST_INTERVAL_SECONDS = 0
    engine.cfg.APP_RPM = 2
    jobs = [engine.enqueue(engine.make_product()) for _ in range(6)]
    def reserve(job):
        return worker.limiter.reserve(job_id=job["id"], user_id=engine.actor["id"], mode="generate_all", key_ids=pool.ids())
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(reserve, jobs))
    assert sum(r.granted for r in results) == 4
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)] * 2


def test_state_and_round_robin_pointer_survive_restart(engine):
    pool, _, worker = configure(engine)
    engine.enqueue(engine.make_product())
    assert worker.run_once()
    restarted = Worker(settings=engine.cfg, clock=engine.clock, pool=KeyPool(engine.cfg))
    engine.enqueue(engine.make_product())
    assert restarted.run_once()
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)]
    deadline = (engine.clock.now_utc() + timedelta(seconds=90)).isoformat()
    engine.setting("key_state", {key_id(A): {"disabled": True, "reason": "auth"}, key_id(B): {"blocked_until": deadline, "reason": "rate_rpm"}})
    assert [k["state"] for k in RateLimiter(settings=engine.cfg.model_copy(), clock=engine.clock, pool=KeyPool(engine.cfg)).snapshot()["keys"]] == ["disabled", "blocked"]


def test_hot_add_releases_daily_waiting_without_midnight(engine, tmp_path):
    engine.cfg.GEMINI_API_KEYS = SecretStr(A)
    pool = KeyPool(engine.cfg, client_factory=lambda _: FakeGeminiClient([GeminiError("rate_rpd")]))
    pool.env_path = tmp_path / ".env"
    worker = Worker(settings=engine.cfg, clock=engine.clock, pool=pool)
    job = engine.enqueue(engine.make_product())
    worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "waiting_quota"
    pool._factory = lambda _: FakeGeminiClient()
    pool.ingest_text(B)
    assert worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "succeeded"
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)]


def test_reset_respects_manual_pause(admin_client, app, settings, tmp_path):
    app.state.env_path = tmp_path / ".env"
    admin_client.put("/api/keys", json={"keys": [A]})
    with tx_immediate(settings=settings) as conn:
        from app.services.rate_limiter import set_runtime
        set_runtime(conn, "key_state", {key_id(A): {"disabled": True, "reason": "auth"}})
        set_runtime(conn, "queue_paused", True)
        set_runtime(conn, "queue_pause_reason", "keys_auth")
    with tx_immediate(settings=settings) as conn:
        set_runtime(conn, "queue_pause_reason", "manual")
    assert admin_client.post(f"/api/keys/{key_id(A)}/reset", json={}).status_code == 200
    assert admin_client.get("/api/quota").json()["queue_paused"]


def test_ingest_failure_preserves_pool_and_both_env_keys(settings, tmp_path, monkeypatch):
    from app.services import env_file
    settings.GEMINI_API_KEY = SecretStr(A)
    pool = KeyPool(settings)
    pool.env_path = tmp_path / ".env"
    original = "GEMINI_API_KEYS=\nGEMINI_API_KEY='" + A + "'\nOTHER=keep\n"
    pool.env_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(env_file.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("write failed")))
    with pytest.raises(OSError):
        pool.ingest_text(B)
    assert pool.ids() == [key_id(A)] and settings.api_keys() == [A]
    assert pool.env_path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob(".env-*.tmp"))


@pytest.mark.parametrize("kind", ["rate_rpm", "rate_unknown"])
@pytest.mark.parametrize("key_count", [1, 2])
def test_key_error_total_cap_stops_automatic_retries(engine, kind, key_count):
    pool, clients, worker = configure(engine, {A: [GeminiError(kind)] * 10, B: [GeminiError(kind)] * 10})
    if key_count == 1:
        pool.reload([A])
    job = engine.enqueue(engine.make_product())
    budget = engine.cfg.MAX_ATTEMPTS * key_count
    for _ in range(budget):
        assert worker.run_once()
        engine.clock.advance(60)
    row = engine.row("jobs", job["id"])
    assert row["state"] == "failed" and row["attempts"] == 0
    assert row["retry_at"] is None and row["finished_at"] is not None
    assert len(attempts(engine)) == budget
    assert all(r["result_code"] == "error" for r in attempts(engine))
    for _ in range(3):
        engine.clock.advance(3600)
        assert not worker.run_once()
    assert len(attempts(engine)) == budget


def test_total_cap_applies_before_fast_failover_to_ready_key(engine):
    engine.cfg.MAX_ATTEMPTS = 1
    pool, _, worker = configure(engine, {A: [GeminiError("rate_rpm")], B: [GeminiError("rate_rpm")]})
    job = engine.enqueue(engine.make_product())
    assert worker.run_once()
    engine.clock.advance(60)  # A is ready when B fails; cap must beat fast failover.
    assert worker.run_once()
    assert engine.row("jobs", job["id"])["state"] == "failed"
    engine.clock.advance(60)
    assert not worker.run_once()
    assert len(attempts(engine)) == 2


def test_unknown_circuit_opens_only_after_threshold_across_all_keys(engine):
    from app.services.queue import CIRCUIT_ERROR_THRESHOLD, cancel_job
    pool, _, worker = configure(engine, {A: [GeminiError("rate_unknown")] * 10, B: [GeminiError("rate_unknown")] * 10})
    threshold = CIRCUIT_ERROR_THRESHOLD * len(pool.ids())
    for index in range(threshold):
        job = engine.enqueue(engine.make_product())
        assert worker.run_once()
        assert worker.limiter.snapshot()["circuit_open"] == (index == threshold - 1)
        cancel_job(job["id"], user=engine.actor, settings=engine.cfg, clock=engine.clock)
        engine.clock.advance(60)
    assert [r["project_label"] for r in attempts(engine)] == [key_id(A), key_id(B)] * CIRCUIT_ERROR_THRESHOLD
    queued = engine.enqueue(engine.make_product())
    assert not worker.run_once()
    assert engine.row("jobs", queued["id"])["state"] == "queued"
    assert engine.scalar("SELECT value_json FROM app_settings WHERE key='consecutive_errors'") == str(threshold)


def test_unknown_errors_on_one_key_do_not_open_pool_circuit(engine):
    from app.services.queue import CIRCUIT_ERROR_THRESHOLD, cancel_job
    pool, _, worker = configure(engine, {A: [GeminiError("rate_unknown")] * 10, B: [GeminiError("rate_unknown")]})
    for _ in range(CIRCUIT_ERROR_THRESHOLD * len(pool.ids())):
        # Force repeated A selections while B has never returned an unknown error.
        engine.setting("last_key_index", 1)
        job = engine.enqueue(engine.make_product())
        assert worker.run_once()
        cancel_job(job["id"], user=engine.actor, settings=engine.cfg, clock=engine.clock)
        engine.clock.advance(60)
        assert not worker.limiter.snapshot()["circuit_open"]
    engine.setting("last_key_index", 0)
    engine.enqueue(engine.make_product())
    assert worker.run_once()  # B now confirms the same failure across the pool.
    assert worker.limiter.snapshot()["circuit_open"]


@pytest.mark.parametrize("interruption", [None, "server"])
def test_unknown_error_streak_resets_on_success_or_other_error(engine, interruption):
    from app.services.queue import cancel_job
    pool, _, worker = configure(engine, {A: [GeminiError("rate_unknown"), GeminiError("rate_unknown")],
                                        B: [GeminiError(interruption)] if interruption else []})
    first = engine.enqueue(engine.make_product())
    assert worker.run_once()
    cancel_job(first["id"], user=engine.actor, settings=engine.cfg, clock=engine.clock)
    engine.clock.advance(60)
    second = engine.enqueue(engine.make_product())
    assert worker.run_once()
    assert engine.scalar("SELECT value_json FROM app_settings WHERE key='consecutive_errors'") == "0"
    assert json.loads(engine.scalar("SELECT value_json FROM app_settings WHERE key='rate_unknown_keys'")) == []
    cancel_job(second["id"], user=engine.actor, settings=engine.cfg, clock=engine.clock)
    engine.clock.advance(60)
    engine.enqueue(engine.make_product())
    assert worker.run_once()
    assert engine.scalar("SELECT value_json FROM app_settings WHERE key='consecutive_errors'") == "1"
    assert not worker.limiter.snapshot()["circuit_open"]


def test_unknown_circuit_threshold_excludes_disabled_keys(engine):
    from app.services.queue import CIRCUIT_ERROR_THRESHOLD
    pool, _, worker = configure(engine, {A: [GeminiError("rate_unknown")] * 10})
    engine.setting("key_state", {key_id(B): {"disabled": True, "reason": "auth"}})
    engine.enqueue(engine.make_product())
    for index in range(CIRCUIT_ERROR_THRESHOLD):
        assert worker.run_once()
        assert worker.limiter.snapshot()["circuit_open"] == (index == CIRCUIT_ERROR_THRESHOLD - 1)
        engine.clock.advance(60)
    assert len(attempts(engine)) == CIRCUIT_ERROR_THRESHOLD
