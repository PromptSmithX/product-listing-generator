"""Durable project-wide quotas; reservations and job claims are one transaction."""
import json
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.clock import Clock
from app.config import Settings
from app.db import connect, tx_immediate
from app.models import JobMode, parse_utc, utcnow


@dataclass(frozen=True)
class Reservation:
    granted: bool
    attempt_id: str | None = None
    reason: str | None = None
    retry_at: str | None = None


def next_reset(now: datetime, timezone_name: str = "America/Los_Angeles") -> datetime:
    local = now.astimezone(ZoneInfo(timezone_name))
    tomorrow = local.date() + timedelta(days=1)
    return datetime.combine(tomorrow, datetime.min.time(), ZoneInfo(timezone_name)).astimezone(timezone.utc)


def runtime_settings(conn) -> dict[str, Any]:
    return {row["key"]: json.loads(row["value_json"]) for row in conn.execute("SELECT * FROM app_settings")}


def set_runtime(conn, key: str, value: Any) -> None:
    conn.execute("INSERT INTO app_settings(key,value_json) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (key, json.dumps(value)))


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class RateLimiter:
    def __init__(self, *, settings: Settings, clock: Clock) -> None:
        self.settings = settings
        self.clock = clock

    def _usage(self, conn, user_id: str | None) -> dict[str, Any]:
        cfg, now = self.settings, self.clock.now_utc()
        runtime = runtime_settings(conn)
        date = now.astimezone(ZoneInfo(cfg.QUOTA_TIMEZONE)).date().isoformat()
        scope = (cfg.GEMINI_PROJECT_LABEL, cfg.GEMINI_MODEL)
        used = conn.execute("SELECT COUNT(*) FROM api_attempts WHERE project_label=? AND model=? AND quota_date=?", (*scope, date)).fetchone()[0]
        user_used = conn.execute("SELECT COUNT(*) FROM api_attempts WHERE project_label=? AND model=? AND quota_date=? AND user_id=?", (*scope, date, user_id)).fetchone()[0]
        rolling = list(conn.execute("SELECT * FROM api_attempts WHERE project_label=? AND model=? AND started_at>? ORDER BY started_at,id", (*scope, _iso(now - timedelta(seconds=60)))))
        latest = conn.execute("SELECT started_at FROM api_attempts WHERE project_label=? AND model=? ORDER BY started_at DESC LIMIT 1", scope).fetchone()
        rpm = min(cfg.PROVIDER_RPM, max(1, int(runtime.get("APP_RPM", runtime.get("app_rpm", cfg.APP_RPM)))))
        rpd = min(cfg.PROVIDER_RPD, max(1, int(runtime.get("APP_RPD", runtime.get("app_rpd", cfg.APP_RPD)))))
        tpm = runtime.get("GEMINI_TPM_LIMIT", runtime.get("gemini_tpm_limit", cfg.GEMINI_TPM_LIMIT))
        external = max(0, int(runtime.get("external_used_adjustment", {}).get(date, 0)))
        return dict(runtime=runtime, date=date, used=used, user_used=user_used, rolling=rolling,
                    latest=latest, rpm=rpm, rpd=rpd, external=external, tpm=tpm)

    def reserve(self, *, job_id: str, user_id: str, mode: JobMode | str, estimated_input_tokens: int = 0) -> Reservation:
        if estimated_input_tokens < 0:
            raise ValueError("Token estimate cannot be negative")
        cfg, now = self.settings, self.clock.now_utc()
        with tx_immediate(settings=cfg) as conn:
            usage = self._usage(conn, user_id)
            runtime = usage["runtime"]
            job = conn.execute("SELECT * FROM jobs WHERE id=? AND user_id=? AND mode=?", (job_id, user_id, str(mode))).fetchone()
            if not job or job["state"] != "queued" or job["attempts"] >= cfg.MAX_ATTEMPTS:
                return Reservation(False, reason="paused")
            if runtime.get("queue_paused", False):
                return Reservation(False, reason="paused")
            if runtime.get("circuit_open", False):
                return Reservation(False, reason="circuit")
            backoff = runtime.get("backoff_until")
            if backoff and parse_utc(backoff) > now:
                return Reservation(False, reason="backoff", retry_at=backoff)
            reset = _iso(next_reset(now, cfg.QUOTA_TIMEZONE))
            if usage["used"] + usage["external"] >= usage["rpd"]:
                return Reservation(False, reason="rpd", retry_at=reset)
            cap = runtime.get("per_user_daily_cap")
            if cap is not None and usage["user_used"] >= int(cap):
                return Reservation(False, reason="user_cap", retry_at=reset)
            deadlines = []
            if len(usage["rolling"]) >= usage["rpm"]:
                deadlines.append(parse_utc(usage["rolling"][-usage["rpm"]]["started_at"]) + timedelta(seconds=60))
            if usage["latest"]:
                interval = parse_utc(usage["latest"]["started_at"]) + timedelta(seconds=cfg.MIN_REQUEST_INTERVAL_SECONDS)
                if interval > now:
                    deadlines.append(interval)
            if deadlines:
                return Reservation(False, reason="rpm", retry_at=_iso(max(deadlines)))
            if usage["tpm"] is not None:
                tokens = sum(max(r["input_tokens"] or 0, r["estimated_input_tokens"]) for r in usage["rolling"])
                if tokens + estimated_input_tokens > int(usage["tpm"]):
                    retry = parse_utc(usage["rolling"][0]["started_at"]) + timedelta(seconds=60) if usage["rolling"] else now + timedelta(seconds=60)
                    return Reservation(False, reason="tpm", retry_at=_iso(retry))
            attempt_id, timestamp = str(uuid4()), utcnow(self.clock)
            conn.execute("INSERT INTO api_attempts(id,job_id,user_id,mode,project_label,model,started_at,quota_date,estimated_input_tokens) VALUES(?,?,?,?,?,?,?,?,?)",
                         (attempt_id, job_id, user_id, str(mode), cfg.GEMINI_PROJECT_LABEL, cfg.GEMINI_MODEL, timestamp, usage["date"], estimated_input_tokens))
            conn.execute("UPDATE jobs SET state='running',attempts=attempts+1,started_at=COALESCE(started_at,?),updated_at=?,retry_at=NULL,lease_until=? WHERE id=?",
                         (timestamp, timestamp, _iso(now + timedelta(seconds=cfg.REQUEST_TIMEOUT_SECONDS + 30)), job_id))
            set_runtime(conn, "last_dispatched_user_id", user_id)
            return Reservation(True, attempt_id=attempt_id)

    def snapshot(self, *, user_id: str | None = None) -> dict[str, Any]:
        cfg, now = self.settings, self.clock.now_utc()
        with closing(connect(cfg)) as conn:
            u = self._usage(conn, user_id)
            runtime = u["runtime"]
            queue_size = conn.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','retry_wait','waiting_quota')").fetchone()[0]
            running = conn.execute("SELECT COUNT(*) FROM jobs WHERE state='running'").fetchone()[0]
        reset = next_reset(now, cfg.QUOTA_TIMEZONE)
        return dict(model=cfg.GEMINI_MODEL, project_label=cfg.GEMINI_PROJECT_LABEL, mock=cfg.GEMINI_MOCK,
                    quota_date=u["date"], timezone=cfg.QUOTA_TIMEZONE, provider_rpm=cfg.PROVIDER_RPM,
                    provider_rpd=cfg.PROVIDER_RPD, app_rpm=u["rpm"], app_rpd=u["rpd"], rpm_used=len(u["rolling"]),
                    used_today=u["used"], external_used_adjustment=u["external"], remaining_today=max(0, u["rpd"]-u["used"]-u["external"]),
                    tpm_limit=u["tpm"], estimated_tokens_last_minute=sum(max(r["input_tokens"] or 0, r["estimated_input_tokens"]) for r in u["rolling"]),
                    queue_size=queue_size, running=running, queue_paused=bool(runtime.get("queue_paused", False)),
                    circuit_open=bool(runtime.get("circuit_open", False)), backoff_until=runtime.get("backoff_until"),
                    next_reset_at=_iso(reset), next_reset_pacific=reset.astimezone(ZoneInfo(cfg.QUOTA_TIMEZONE)).isoformat(),
                    per_user_daily_cap=runtime.get("per_user_daily_cap"), user_used_today=u["user_used"], estimate_only=True)

    def usage_summary(self, *, user_id: str | None = None) -> dict[str, Any]:
        """Same authoritative estimate used by HTTP and admin consumers."""
        return self.snapshot(user_id=user_id)
