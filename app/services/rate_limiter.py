"""Durable per-key quotas; reservations and job claims are one transaction."""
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
    key_id: str | None = None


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
    def __init__(self, *, settings: Settings, clock: Clock, pool=None) -> None:
        self.settings, self.clock, self.pool = settings, clock, pool

    def _ids(self):
        if self.pool is not None:
            return self.pool.ids()
        from app.services.key_pool import key_id
        return [key_id(k) for k in self.settings.api_keys()] or (["key:mock"] if self.settings.GEMINI_MOCK else [])

    def _usage(self, conn, user_id: str | None, key_ids=None) -> dict[str, Any]:
        cfg, now = self.settings, self.clock.now_utc()
        runtime = runtime_settings(conn)
        date = now.astimezone(ZoneInfo(cfg.QUOTA_TIMEZONE)).date().isoformat()
        ids = self._ids() if key_ids is None else key_ids
        rpm = min(cfg.PROVIDER_RPM, max(1, int(runtime.get("APP_RPM", runtime.get("app_rpm", cfg.APP_RPM)))))
        rpd = min(cfg.PROVIDER_RPD, max(1, int(runtime.get("APP_RPD", runtime.get("app_rpd", cfg.APP_RPD)))))
        tpm = runtime.get("GEMINI_TPM_LIMIT", runtime.get("gemini_tpm_limit", cfg.GEMINI_TPM_LIMIT))
        external = max(0, int(runtime.get("external_used_adjustment", {}).get(date, 0)))
        keys = []
        for index, ident in enumerate(ids):
            # Existing single-project reservations remain charged to the first key.
            labels = [ident] + ([cfg.GEMINI_PROJECT_LABEL] if index == 0 else [])
            scope = "project_label IN (" + ",".join("?" for _ in labels) + ") AND model=?"
            args = (*labels, cfg.GEMINI_MODEL)
            used = conn.execute("SELECT COUNT(*) FROM api_attempts WHERE " + scope + " AND quota_date=?", (*args, date)).fetchone()[0]
            rolling = list(conn.execute("SELECT * FROM api_attempts WHERE " + scope + " AND started_at>? ORDER BY started_at,id", (*args, _iso(now - timedelta(seconds=60)))))
            latest = conn.execute("SELECT started_at FROM api_attempts WHERE " + scope + " ORDER BY started_at DESC LIMIT 1", args).fetchone()
            state = runtime.get("key_state", {}).get(ident, {})
            blocked = state.get("blocked_until")
            active_block = bool(blocked and parse_utc(blocked) > now)
            keys.append(dict(id=ident, used=used, rolling=rolling, latest=latest, disabled=bool(state.get("disabled")),
                             blocked_until=blocked if active_block else None, reason=state.get("reason"),
                             external=external if index == 0 else 0))
        user_used = conn.execute("SELECT COUNT(*) FROM api_attempts WHERE model=? AND quota_date=? AND user_id=?", (cfg.GEMINI_MODEL, date, user_id)).fetchone()[0]
        usable = [k for k in keys if not k["disabled"] and not k["blocked_until"]]
        return dict(runtime=runtime, date=date, keys=keys, used=sum(k["used"] for k in keys), user_used=user_used,
                    rpm=rpm, rpd=rpd * len(usable), per_key_rpd=rpd, external=external, tpm=tpm)

    def reserve(self, *, job_id: str, user_id: str, mode: JobMode | str, key_ids: list[str] | None = None, estimated_input_tokens: int = 0) -> Reservation:
        if estimated_input_tokens < 0:
            raise ValueError("Token estimate cannot be negative")
        cfg, now = self.settings, self.clock.now_utc()
        key_ids = self._ids() if key_ids is None else key_ids
        with tx_immediate(settings=cfg) as conn:
            usage = self._usage(conn, user_id, key_ids)
            runtime = usage["runtime"]
            job = conn.execute("SELECT * FROM jobs WHERE id=? AND user_id=? AND mode=?", (job_id, user_id, str(mode))).fetchone()
            if not job or job["state"] != "queued" or job["attempts"] >= cfg.MAX_ATTEMPTS or runtime.get("queue_paused", False):
                return Reservation(False, reason="paused")
            if runtime.get("circuit_open", False):
                return Reservation(False, reason="circuit")
            backoff = runtime.get("backoff_until")
            if backoff and parse_utc(backoff) > now:
                return Reservation(False, reason="backoff", retry_at=backoff)
            keys = usage["keys"]
            enabled = [k for k in keys if not k["disabled"]]
            if not enabled:
                return Reservation(False, reason="no_keys")
            reset = next_reset(now, cfg.QUOTA_TIMEZONE)
            cap = runtime.get("per_user_daily_cap")
            if cap is not None and usage["user_used"] >= int(cap):
                return Reservation(False, reason="user_cap", retry_at=_iso(reset))
            pointer = int(runtime.get("last_key_index", -1))
            ordered = [(pointer + offset) % len(keys) for offset in range(1, len(keys) + 1)]
            denials = []
            for index in ordered:
                key = keys[index]
                if key["disabled"]:
                    continue
                daily = key["used"] + key["external"] >= usage["per_key_rpd"] or (key["blocked_until"] and key["reason"] == "rate_rpd")
                if daily:
                    denials.append(("rpd", parse_utc(key["blocked_until"]) if key["blocked_until"] else reset))
                    continue
                deadlines = []
                reason = "rpm"
                if key["blocked_until"]:
                    deadlines.append(parse_utc(key["blocked_until"]))
                    reason = "backoff"
                rolling = key["rolling"]
                if len(rolling) >= usage["rpm"]:
                    deadlines.append(parse_utc(rolling[-usage["rpm"]]["started_at"]) + timedelta(seconds=60))
                if key["latest"]:
                    interval = parse_utc(key["latest"]["started_at"]) + timedelta(seconds=cfg.MIN_REQUEST_INTERVAL_SECONDS)
                    if interval > now:
                        deadlines.append(interval)
                if usage["tpm"] is not None:
                    # Find when enough rolling reservations expire to admit this estimate.
                    tokens = sum(max(r["input_tokens"] or 0, r["estimated_input_tokens"]) for r in rolling)
                    if tokens + estimated_input_tokens > int(usage["tpm"]):
                        retry = now + timedelta(seconds=60)
                        for row in rolling:
                            tokens -= max(row["input_tokens"] or 0, row["estimated_input_tokens"])
                            retry = parse_utc(row["started_at"]) + timedelta(seconds=60)
                            if tokens + estimated_input_tokens <= int(usage["tpm"]):
                                break
                        deadlines.append(retry)
                        if reason == "rpm" and len(deadlines) == 1:
                            reason = "tpm"
                if deadlines:
                    denials.append((reason, max(deadlines)))
                    continue
                attempt_id, timestamp = str(uuid4()), utcnow(self.clock)
                conn.execute("INSERT INTO api_attempts(id,job_id,user_id,mode,project_label,model,started_at,quota_date,estimated_input_tokens) VALUES(?,?,?,?,?,?,?,?,?)",
                             (attempt_id, job_id, user_id, str(mode), key["id"], cfg.GEMINI_MODEL, timestamp, usage["date"], estimated_input_tokens))
                conn.execute("UPDATE jobs SET state='running',attempts=attempts+1,started_at=COALESCE(started_at,?),updated_at=?,retry_at=NULL,lease_until=? WHERE id=?",
                             (timestamp, timestamp, _iso(now + timedelta(seconds=cfg.REQUEST_TIMEOUT_SECONDS + 30)), job_id))
                set_runtime(conn, "last_dispatched_user_id", user_id)
                set_runtime(conn, "last_key_index", index)
                return Reservation(True, attempt_id=attempt_id, key_id=key["id"])
            reason = "rpd" if all(r == "rpd" for r, _ in denials) else min((item for item in denials if item[0] != "rpd"), key=lambda item: item[1])[0]
            return Reservation(False, reason=reason, retry_at=_iso(min(d for _, d in denials)))

    def snapshot(self, *, user_id: str | None = None, key_ids=None, last4=None) -> dict[str, Any]:
        cfg, now = self.settings, self.clock.now_utc()
        key_ids = self._ids() if key_ids is None else key_ids
        with closing(connect(cfg)) as conn:
            u = self._usage(conn, user_id, key_ids)
            runtime = u["runtime"]
            queue_size = conn.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','retry_wait','waiting_quota')").fetchone()[0]
            running = conn.execute("SELECT COUNT(*) FROM jobs WHERE state='running'").fetchone()[0]
        suffix = last4 or (self.pool.last4 if self.pool is not None else lambda ident: None)
        keys = [dict(id=k["id"], last4=suffix(k["id"]), used_today=k["used"], rpm_used=len(k["rolling"]),
                     state="disabled" if k["disabled"] else "blocked" if k["blocked_until"] else "ready", blocked_until=k["blocked_until"]) for k in u["keys"]]
        count = sum(k["state"] == "ready" for k in keys)
        rolling = [r for k in u["keys"] for r in k["rolling"]]
        reset = next_reset(now, cfg.QUOTA_TIMEZONE)
        remaining = sum(max(0, u["per_key_rpd"] - k["used"] - k["external"]) for k in u["keys"] if not k["disabled"] and not k["blocked_until"])
        return dict(model=cfg.GEMINI_MODEL, project_label=cfg.GEMINI_PROJECT_LABEL, mock=cfg.GEMINI_MOCK, keys=keys,
                    quota_date=u["date"], timezone=cfg.QUOTA_TIMEZONE, provider_rpm=cfg.PROVIDER_RPM * count,
                    provider_rpd=cfg.PROVIDER_RPD * count, app_rpm=u["rpm"] * count, app_rpd=u["per_key_rpd"] * count,
                    rpm_used=len(rolling), used_today=u["used"], external_used_adjustment=u["external"], remaining_today=remaining,
                    tpm_limit=u["tpm"] * count if u["tpm"] is not None else None,
                    estimated_tokens_last_minute=sum(max(r["input_tokens"] or 0, r["estimated_input_tokens"]) for r in rolling),
                    queue_size=queue_size, running=running, queue_paused=bool(runtime.get("queue_paused", False)),
                    circuit_open=bool(runtime.get("circuit_open", False)), backoff_until=runtime.get("backoff_until"),
                    next_reset_at=_iso(reset), next_reset_pacific=reset.astimezone(ZoneInfo(cfg.QUOTA_TIMEZONE)).isoformat(),
                    per_user_daily_cap=runtime.get("per_user_daily_cap"), user_used_today=u["user_used"], estimate_only=True)

    def usage_summary(self, *, user_id: str | None = None) -> dict[str, Any]:
        return self.snapshot(user_id=user_id)
