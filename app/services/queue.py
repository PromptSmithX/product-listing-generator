"""Persistent sequential queue, immutable inputs, conservative quota accounting."""
import hashlib
import json
import logging
import random
import threading
from io import BytesIO
from contextlib import closing
from datetime import timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.auth import ApiError
from app.clock import Clock
from app.config import Settings
from app.db import connect, tx_immediate
from app.models import ACTIVE_JOB_STATES, JobMode, parse_utc, utcnow
from app.schemas import Evidence, ProfileConstraints, RefreshMetadata
from app.services import cache, images, prompts, validation
from app.services.gemini import GeminiClient, GeminiError, GeminiResult, classify_error
from app.services.key_pool import KeyPool
from app.services.rate_limiter import RateLimiter, next_reset, runtime_settings, set_runtime

logger = logging.getLogger(__name__)
CIRCUIT_ERROR_THRESHOLD = 3


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def serialize_job(row: Any) -> dict[str, Any]:
    """Single staff-safe serializer, also available to product/admin routes."""
    keys = ("id", "user_id", "product_id", "base_revision_id", "mode", "state", "attempts", "retry_at", "lease_until",
            "error_code", "error_message", "created_at", "updated_at", "started_at", "finished_at")
    result = {key: row[key] for key in keys}
    result["discard_result"] = bool(row["discard_result"])
    stored = json.loads(row["result_json"]) if row["result_json"] else None
    result["result"] = {"revision_id": stored.get("revision_id"), "source": stored.get("source", "gemini"),
                        "superseded": bool(stored.get("superseded", False))} if stored else None
    return result


def _owned_job(conn, job_id: str, user: dict[str, Any]):
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None or (user["role"] != "admin" and row["user_id"] != user["id"]):
        raise ApiError(404, "job_not_found", "Job was not found.")
    return row


def _snapshot(conn, product, mode: str, settings: Settings) -> dict[str, Any]:
    if product is None:
        profile_row = conn.execute("SELECT * FROM marketplace_profiles WHERE active=1 ORDER BY id LIMIT 1").fetchone()
    else:
        profile_row = conn.execute("SELECT * FROM marketplace_profiles WHERE id=? AND version=?", (product["profile_id"], product["profile_version"])).fetchone()
    if profile_row is None:
        raise ApiError(422, "profile_not_found", "A valid marketplace profile is required.")
    profile = ProfileConstraints.model_validate_json(profile_row["constraints_json"])
    prompt = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (profile_row["prompt_version_id"],)).fetchone()
    language = product["language"] if product else profile.language
    system = prompts.compose_prompt(business_prompt=prompt["text"], profile=profile, marketplace=profile_row["id"], language=language)
    facts = json.loads(product["facts_json"]) if product else {"product_type": "Poster", "design_summary": "Simple blue circle on a white background"}
    title, evidence = None, None
    if mode == "refresh_from_title":
        revision = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (product["current_revision_id"],)).fetchone()
        if revision is None or not revision["title"].strip():
            raise ApiError(422, "title_required", "Refresh requires a current title.")
        title = revision["title"]
        stored_evidence = json.loads(revision["evidence_json"])
        if stored_evidence and not revision["needs_review"]:
            try:
                evidence = Evidence.model_validate(stored_evidence)
            except ValueError:
                pass
    image_rows = list(conn.execute("SELECT * FROM product_images WHERE product_id=? ORDER BY sort_order,id", (product["id"],))) if product else []
    images.ensure_images_available(image_rows, settings=settings)
    if product and not image_rows and evidence is None:
        raise ApiError(422, "images_required", "Product images or stored evidence are required.")
    if len(image_rows) > settings.MAX_IMAGES_PER_PRODUCT:
        raise ApiError(422, "too_many_images", "Product image limit exceeded.")
    task = prompts.build_task_data(mode="generate_all" if mode == "test_api" else mode, profile=profile, verified_facts=facts, language=language,
                                   product_type=product["product_type"] if product else "Auto", approved_title=title, visual_evidence=evidence)
    composed_hash = hashlib.sha256(system.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    key = cache.make_cache_key(image_hashes=[r["sha256"] for r in image_rows], facts={"verified_facts": facts, "product_type": product["product_type"] if product else "Auto"},
                               profile_id=profile_row["id"], profile_version=profile_row["version"], language=language,
                               prompt_hash=composed_hash, model=settings.GEMINI_MODEL, mode=mode, approved_title=title)
    return {"mode": mode, "profile": {"id": profile_row["id"], "version": profile_row["version"], "constraints": profile.model_dump()},
            "prompt": {"id": prompt["id"], "version": prompt["version"], "hash": composed_hash, "base_version": prompt["base_version"],
                       "business_text": prompt["text"], "system_prompt": system}, "task_data": task,
            "images": [{k: r[k] for k in ("id", "processed_path", "sha256", "mime")} for r in image_rows] if evidence is None else [],
            "cache_key": key, "preprocess_version": cache.PREPROCESS_VERSION}


def _write_revision(conn, *, product_id: str, title: str, description: str, tags: list[str], evidence: Any,
                    warnings: list[str], errors: list[str], needs_review: bool, source: str, snapshot: dict[str, Any], timestamp: str) -> str:
    revision_id = str(uuid4())
    number = conn.execute("SELECT COALESCE(MAX(revision_no),0)+1 FROM listing_revisions WHERE product_id=?", (product_id,)).fetchone()[0]
    conn.execute("INSERT INTO listing_revisions(id,product_id,revision_no,title,description,tags_json,evidence_json,warnings_json,errors_json,needs_review,approval_state,source,prompt_version_id,profile_snapshot_json,cache_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (revision_id, product_id, number, title, description, _json(tags), _json(evidence or {}), _json(warnings), _json(errors), int(needs_review),
                  "needs_review" if needs_review else "draft", source, snapshot["prompt"]["id"], _json(snapshot["profile"]["constraints"]), snapshot["cache_key"], timestamp))
    conn.execute("UPDATE products SET current_revision_id=?,updated_at=? WHERE id=?", (revision_id, timestamp, product_id))
    return revision_id


def enqueue_jobs(*, product_ids: list[str], user: dict[str, Any], mode: JobMode | str, idempotency_key: str, settings: Settings, clock: Clock, force: bool = False) -> list[dict[str, Any]]:
    try:
        mode = JobMode(mode).value
    except ValueError:
        raise ApiError(422, "invalid_mode", "Unsupported job mode.") from None
    if not idempotency_key.strip() or len(idempotency_key) > 256:
        raise ApiError(422, "invalid_idempotency_key", "A valid idempotency key is required.")
    if mode == "test_api":
        if user["role"] != "admin":
            raise ApiError(403, "admin_required", "Administrator access is required.")
        if product_ids:
            raise ApiError(422, "invalid_selection", "Test API does not accept products.")
    elif not 1 <= len(product_ids) <= 100 or len(set(product_ids)) != len(product_ids):
        raise ApiError(422, "invalid_selection", "Select between 1 and 100 unique products.")
    result = []
    with tx_immediate(settings=settings) as conn:
        products = []
        for product_id in product_ids:
            product = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
            if product is None or (user["role"] != "admin" and product["owner_id"] != user["id"]):
                raise ApiError(404, "product_not_found", "Product was not found.")
            products.append(product)
        for product in products if mode != "test_api" else [None]:
            product_id = product["id"] if product else None
            existing = conn.execute("SELECT * FROM jobs WHERE user_id=? AND idempotency_key=? AND product_id IS ? AND mode=?", (user["id"], idempotency_key, product_id, mode)).fetchone()
            if existing is None and product is not None:
                existing = conn.execute("SELECT * FROM jobs WHERE product_id=? AND mode=? AND state IN ('queued','running','retry_wait','waiting_quota')", (product_id, mode)).fetchone()
            if existing is not None:
                result.append(dict(existing))
                continue
            snapshot = _snapshot(conn, product, mode, settings)
            timestamp, job_id = utcnow(clock), str(uuid4())
            base = product["current_revision_id"] if product else None
            conn.execute("INSERT INTO jobs(id,user_id,product_id,base_revision_id,mode,idempotency_key,input_snapshot_json,cache_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (job_id, user["id"], product_id, base, mode, idempotency_key, _json(snapshot), snapshot["cache_key"], timestamp, timestamp))
            cached = cache.lookup(snapshot["cache_key"], owner_id=product["owner_id"], settings=settings) if product is not None and not force else None
            if cached:
                revision_id = _write_revision(conn, product_id=product_id, title=cached["title"], description=cached["description"], tags=json.loads(cached["tags_json"]),
                                               evidence=json.loads(cached["evidence_json"]), warnings=json.loads(cached["warnings_json"]), errors=[], needs_review=False,
                                               source="cache", snapshot=snapshot, timestamp=timestamp)
                conn.execute("UPDATE jobs SET state='succeeded',result_json=?,finished_at=? WHERE id=?",
                             (_json({"revision_id": revision_id, "source": "cache", "superseded": False}), timestamp, job_id))
            result.append(dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()))
    return result


def cancel_job(job_id: str, *, user: dict[str, Any], settings: Settings, clock: Clock) -> dict[str, Any]:
    with tx_immediate(settings=settings) as conn:
        row = _owned_job(conn, job_id, user)
        if row["state"] == "running":
            conn.execute("UPDATE jobs SET discard_result=1,updated_at=? WHERE id=?", (utcnow(clock), job_id))
        elif row["state"] in ACTIVE_JOB_STATES:
            conn.execute("UPDATE jobs SET state='canceled',finished_at=?,updated_at=?,retry_at=NULL,lease_until=NULL WHERE id=?", (utcnow(clock), utcnow(clock), job_id))
        return dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def retry_job(job_id: str, *, user: dict[str, Any], settings: Settings, clock: Clock) -> dict[str, Any]:
    with tx_immediate(settings=settings) as conn:
        row = _owned_job(conn, job_id, user)
        if row["state"] not in {"failed", "interrupted", "needs_review"} or row["attempts"] >= settings.MAX_ATTEMPTS:
            raise ApiError(409, "retry_unavailable", "Job cannot be retried; create a confirmed new job.")
        if row["product_id"]:
            product = conn.execute("SELECT * FROM products WHERE id=?", (row["product_id"],)).fetchone()
            if product["current_revision_id"] != row["base_revision_id"]:
                raise ApiError(409, "stale_job", "Product changed; create a new job.")
            if conn.execute("SELECT 1 FROM jobs WHERE product_id=? AND mode=? AND state IN ('queued','running','retry_wait','waiting_quota')", (row["product_id"], row["mode"])).fetchone():
                raise ApiError(409, "active_job", "Another job is already active.")
        conn.execute("UPDATE jobs SET state='queued',retry_at=NULL,lease_until=NULL,error_code=NULL,error_message=NULL,result_json=NULL,discard_result=0,finished_at=NULL,updated_at=? WHERE id=?", (utcnow(clock), job_id))
        return dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


class Worker:
    def __init__(self, *, settings: Settings, clock: Clock, pool: KeyPool | None = None, gemini_client: GeminiClient | None = None) -> None:
        self.settings, self.clock = settings, clock
        self.pool = pool if pool is not None else KeyPool.single(settings, gemini_client) if gemini_client is not None else KeyPool(settings)
        self.client = gemini_client  # Existing callers can script their injected fake.
        self.limiter = RateLimiter(settings=settings, clock=clock, pool=self.pool)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dispatch_lock = threading.Lock()
        self._last_purge_date: str | None = None
        with tx_immediate(settings=settings) as conn:
            self._interrupt_running(conn, utcnow(clock), expired_only=False)

    def _interrupt_running(self, conn, timestamp: str, *, expired_only: bool) -> int:
        """Preserve unknown dispatch outcomes without ever requeuing them."""
        condition = "state='running'"
        parameters = ()
        if expired_only:
            condition += " AND lease_until<?"
            parameters = (timestamp,)
        conn.execute("UPDATE api_attempts SET result_code='interrupted',error_code='interrupted',finished_at=? WHERE finished_at IS NULL AND job_id IN (SELECT id FROM jobs WHERE " + condition + ")", (timestamp, *parameters))
        return conn.execute("UPDATE jobs SET state='interrupted',error_code='interrupted',error_message='Request outcome is unknown; explicit retry is required.',retry_at=NULL,lease_until=NULL,finished_at=?,updated_at=? WHERE " + condition, (timestamp, timestamp, *parameters)).rowcount

    def _due_promotions(self, conn, runtime: dict[str, Any], timestamp: str, key_ids) -> list[str]:
        due_ids = [row[0] for row in conn.execute("SELECT id FROM jobs WHERE state='retry_wait' AND retry_at<=?", (timestamp,))]
        if runtime.get("auto_resume_after_reset", True):
            for job in conn.execute("SELECT * FROM jobs WHERE state='waiting_quota'"):
                due = job["retry_at"] is not None and job["retry_at"] <= timestamp
                # New keys, key resets or allowance increases can release a job
                # before reset; each provider-blocked key retains its own deadline.
                if not due and job["error_code"] in {"rpd", "rate_rpd", "user_cap"}:
                    usage = self.limiter._usage(conn, job["user_id"], key_ids)
                    cap = runtime.get("per_user_daily_cap")
                    due = any(not k["disabled"] and not k["blocked_until"] and k["used"] + k["external"] < usage["per_key_rpd"] for k in usage["keys"]) and (cap is None or usage["user_used"] < int(cap))
                if due:
                    due_ids.append(job["id"])
        return due_ids

    def _load_images(self, snapshot: dict[str, Any]) -> list[tuple[bytes, str]]:
        if snapshot["mode"] == "test_api":
            # A tiny deterministic image exercises the same multimodal request path.
            from PIL import Image
            buffer = BytesIO()
            Image.new("RGB", (8, 8), (40, 120, 200)).save(buffer, "PNG")
            return [(buffer.getvalue(), "image/png")]
        root = self.settings.DATA_DIR.resolve()
        parts = []
        for image in snapshot["images"]:
            path = (root / image["processed_path"]).resolve()
            if not path.is_relative_to(root):
                raise ValueError("Invalid stored image")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != image["sha256"]:
                raise ValueError("Stored image changed")
            parts.append((raw, image["mime"]))
        images.validate_inline_images(parts)
        return parts

    def _purge(self) -> None:
        """Daily integration hook; never delete quota attempts or audit records."""
        date = self.clock.now_utc().date().isoformat()
        if date == self._last_purge_date:
            return
        hook = getattr(images, "cleanup_retention", None)
        if hook is not None:
            with closing(connect(self.settings)) as conn:
                runtime = runtime_settings(conn)
                active = [r[0] for r in conn.execute("SELECT DISTINCT product_id FROM jobs WHERE state IN ('queued','running','retry_wait','waiting_quota') AND product_id IS NOT NULL")]
            retention = runtime.get("retention_days", 30)
            if retention is not None:
                hook(settings=self.settings, clock=self.clock, retention_days=retention, active_product_ids=active)
        self._last_purge_date = date

    def run_once(self) -> bool:
        with self._dispatch_lock:
            return self._run_once()

    def _run_once(self) -> bool:
        self._purge()
        now = utcnow(self.clock)
        key_ids = self.pool.ids()
        # An idle poll only reads. Recheck due transitions under a write lock
        # because HTTP cancellation/settings changes may race this observation.
        with closing(connect(self.settings)) as conn:
            runtime = runtime_settings(conn)
            due_ids = self._due_promotions(conn, runtime, now, key_ids)
            expired = conn.execute("SELECT 1 FROM jobs WHERE state='running' AND lease_until<? LIMIT 1", (now,)).fetchone() is not None
            candidates = list(conn.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created_at,id"))
            last = runtime.get("last_dispatched_user_id")
        promoted = interrupted = 0
        if due_ids or expired:
            with tx_immediate(settings=self.settings) as conn:
                runtime = runtime_settings(conn)
                interrupted = self._interrupt_running(conn, now, expired_only=True)
                for job_id in self._due_promotions(conn, runtime, now, key_ids):
                    promoted += conn.execute("UPDATE jobs SET state='queued',updated_at=? WHERE id=? AND state IN ('retry_wait','waiting_quota')", (now, job_id)).rowcount
                candidates = list(conn.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created_at,id"))
                last = runtime.get("last_dispatched_user_id")
        # Round robin by user's oldest queued item, preserving FIFO within user.
        heads = {}
        for job in candidates:
            heads.setdefault(job["user_id"], job)
        users = sorted(heads)
        if last is not None:
            users = [u for u in users if u > last] + [u for u in users if u <= last]
        progressed = promoted > 0 or interrupted > 0
        for user_id in users:
            job = heads[user_id]
            snapshot = json.loads(job["input_snapshot_json"])
            try:
                image_parts = self._load_images(snapshot)
            except (OSError, ValueError, ApiError):
                with tx_immediate(settings=self.settings) as conn:
                    conn.execute("UPDATE jobs SET state='failed',error_code='input_unavailable',error_message='Stored input is unavailable or invalid.',finished_at=?,updated_at=? WHERE id=? AND state='queued'", (now, now, job["id"]))
                progressed = True
                continue
            # UTF-8 bytes are a conservative text estimate; reserve per-image allowance.
            estimate = len(snapshot["prompt"]["system_prompt"].encode("utf-8")) + len(_json(snapshot["task_data"]).encode("utf-8")) + 4096 * len(image_parts)
            with self.pool.selection():
                reservation = self.limiter.reserve(job_id=job["id"], user_id=user_id, mode=job["mode"], key_ids=self.pool.ids(), estimated_input_tokens=estimate)
                client = self.pool.client(reservation.key_id) if reservation.granted else None
            if not reservation.granted:
                if reservation.reason in {"rpd", "user_cap"}:
                    with tx_immediate(settings=self.settings) as conn:
                        conn.execute("UPDATE jobs SET state='waiting_quota',retry_at=?,error_code=?,error_message='Daily allowance reached; waiting for reset.',updated_at=? WHERE id=? AND state='queued'", (reservation.retry_at, reservation.reason, now, job["id"]))
                    progressed = True
                continue
            try:
                result = client.generate(system_prompt=snapshot["prompt"]["system_prompt"], task_data=snapshot["task_data"], images=image_parts, refresh=job["mode"] == "refresh_from_title")
            except Exception as exc:
                self._error(job["id"], reservation.attempt_id, classify_error(exc), reservation.key_id)
            else:
                try:
                    self._success(job["id"], reservation.attempt_id, snapshot, result)
                except Exception:
                    # Local finalization failure must never trigger another provider call.
                    with tx_immediate(settings=self.settings) as conn:
                        conn.execute("UPDATE api_attempts SET result_code='error',error_code='finalization_failed',finished_at=?,input_tokens=?,output_tokens=?,latency_ms=? WHERE id=?", (utcnow(self.clock), result.input_tokens, result.output_tokens, result.latency_ms, reservation.attempt_id))
                        conn.execute("UPDATE jobs SET state=CASE WHEN discard_result=1 THEN 'canceled' ELSE 'needs_review' END,error_code='finalization_failed',error_message='Output could not be stored; manual review is required.',result_json=?,lease_until=NULL,finished_at=?,updated_at=? WHERE id=?", (_json({"metadata": result.parsed.model_dump(), "source": "mock" if self.settings.GEMINI_MOCK else "gemini", "superseded": False}), utcnow(self.clock), utcnow(self.clock), job["id"]))
            return True
        return progressed

    def _success(self, job_id: str, attempt_id: str, snapshot: dict[str, Any], result: GeminiResult) -> None:
        refresh = snapshot["mode"] == "refresh_from_title"
        metadata = result.parsed
        if refresh:
            # Ignore unsolicited model titles/evidence even from an injected client.
            data = metadata.model_dump()
            metadata = RefreshMetadata.model_validate({key: data[key] for key in RefreshMetadata.model_fields})
        validated = validation.validate_metadata(
            metadata,
            ProfileConstraints.model_validate(snapshot["profile"]["constraints"]),
            approved_title=snapshot["task_data"].get("approved_title") if refresh else None,
            product_type=snapshot["task_data"].get("product_type"),
        )
        metadata = validated.metadata
        timestamp = utcnow(self.clock)
        source = "mock" if self.settings.GEMINI_MOCK else "gemini"
        with tx_immediate(settings=self.settings) as conn:
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            discarded = bool(job["discard_result"])
            conn.execute("UPDATE api_attempts SET result_code=?,finished_at=?,input_tokens=?,output_tokens=?,latency_ms=? WHERE id=?", ("discarded" if discarded else "success", timestamp, result.input_tokens, result.output_tokens, result.latency_ms, attempt_id))
            set_runtime(conn, "consecutive_errors", 0)
            set_runtime(conn, "rate_unknown_keys", [])
            set_runtime(conn, "provider_rpd_blocked_date", None)
            stored: dict[str, Any] = {"metadata": metadata.model_dump(), "raw_text": result.raw_text, "revision_id": None, "source": source, "superseded": False}
            state = "succeeded"
            if discarded:
                state = "canceled"
                stored = {"revision_id": None, "source": source, "superseded": False}
            elif job["product_id"]:
                product = conn.execute("SELECT * FROM products WHERE id=?", (job["product_id"],)).fetchone()
                if product["current_revision_id"] != job["base_revision_id"]:
                    stored["superseded"], state = True, "needs_review"
                else:
                    base = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (job["base_revision_id"],)).fetchone() if refresh else None
                    review = bool(metadata.needs_review or validated.errors or validated.warnings)
                    evidence = json.loads(base["evidence_json"]) if refresh else metadata.visual_evidence.model_dump()
                    stored["revision_id"] = _write_revision(conn, product_id=product["id"], title=base["title"] if refresh else metadata.title,
                                                            description=metadata.description, tags=metadata.tags, evidence=evidence,
                                                            warnings=list(dict.fromkeys(metadata.warnings + validated.warnings)), errors=validated.errors,
                                                            needs_review=review, source=source, snapshot=snapshot, timestamp=timestamp)
                    state = "needs_review" if review else "succeeded"
            conn.execute("UPDATE jobs SET state=?,result_json=?,error_code=NULL,error_message=NULL,lease_until=NULL,retry_at=NULL,finished_at=?,updated_at=? WHERE id=?", (state, _json(stored), timestamp, timestamp, job_id))

    def _error(self, job_id: str, attempt_id: str, error: GeminiError, key_id: str) -> None:
        now = self.clock.now_utc()
        timestamp = utcnow(self.clock)
        messages = {
            "bad_request": "Google từ chối request", "auth": "Không thể xác thực với Google",
            "model_not_found": "Google không tìm thấy model", "server": "Google tạm thời gặp lỗi",
            "timeout": "Request hết thời gian chờ; quota có thể đã được tính",
            "rate_rpm": "Đã đạt giới hạn request mỗi phút", "rate_rpd": "Đã đạt quota mỗi ngày",
            "rate_unknown": "Google giới hạn quota", "safety": "Google chặn nội dung vì an toàn",
            "empty": "Google trả về nội dung trống", "truncated": "Nội dung Google trả về bị cắt",
            "invalid_json": "Nội dung Google trả về không đúng định dạng",
        }
        message = messages[error.kind]
        if error.detail:
            message += f": {self.pool.redact(error.detail)}"
        message = message[:400]
        logger.warning("Gemini attempt failed (%s, %s)", type(error).__name__, error.kind)
        with self.pool.selection(), tx_immediate(settings=self.settings) as conn:
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            conn.execute("UPDATE api_attempts SET result_code=?,error_code=?,finished_at=? WHERE id=?", ("discarded" if job["discard_result"] else "error", error.kind, timestamp, attempt_id))
            runtime = runtime_settings(conn)
            state, retry_at = "failed", None
            delay = max(error.retry_after_seconds or 0, (5 if job["attempts"] == 1 else 15) + random.uniform(0, 1))
            deadline = now + timedelta(seconds=delay)
            key_error = error.kind in {"rate_rpm", "rate_rpd", "rate_unknown", "auth"}
            states = runtime.get("key_state", {})
            if key_error:
                if error.kind == "auth":
                    states[key_id] = {"disabled": True, "reason": "auth"}
                else:
                    if error.kind == "rate_rpd":
                        deadline = next_reset(now, self.settings.QUOTA_TIMEZONE)
                    states[key_id] = {"blocked_until": deadline.isoformat(timespec="microseconds"), "reason": error.kind}
                set_runtime(conn, "key_state", states)
                # Keep every quota reservation; refund only the job retry budget.
                conn.execute("UPDATE jobs SET attempts=max(0,attempts-1) WHERE id=?", (job_id,))
            ids = self.pool.ids()
            other_usable = any(ident != key_id and not states.get(ident, {}).get("disabled") and
                               (not states.get(ident, {}).get("blocked_until") or parse_utc(states[ident]["blocked_until"]) <= now) for ident in ids)
            if error.kind == "auth" and ids and all(states.get(ident, {}).get("disabled") for ident in ids) and not runtime.get("queue_paused"):
                set_runtime(conn, "queue_paused", True)
                set_runtime(conn, "queue_pause_reason", "keys_auth")
            if error.kind == "model_not_found":
                set_runtime(conn, "queue_paused", True)
                set_runtime(conn, "queue_pause_reason", "model_not_found")
            enabled_ids = {ident for ident in ids if not states.get(ident, {}).get("disabled")}
            if error.kind == "rate_unknown":
                previous_count = int(runtime.get("consecutive_errors", 0))
                failed_keys = set(runtime.get("rate_unknown_keys", [])) if previous_count else set()
                failed_keys = (failed_keys | {key_id}) & enabled_ids
                count = previous_count + 1
                set_runtime(conn, "consecutive_errors", count)
                set_runtime(conn, "rate_unknown_keys", sorted(failed_keys))
                # Temporary blocks must still count: blocking the current key
                # must not reduce this threshold to one key or trip the circuit
                # while another enabled key has not failed in this streak.
                if enabled_ids and failed_keys >= enabled_ids and count >= CIRCUIT_ERROR_THRESHOLD * len(enabled_ids):
                    set_runtime(conn, "circuit_open", True)
            else:
                set_runtime(conn, "consecutive_errors", 0)
                set_runtime(conn, "rate_unknown_keys", [])
            total_attempts = conn.execute("SELECT count(*) FROM api_attempts WHERE job_id=?", (job_id,)).fetchone()[0]
            within_total_budget = total_attempts < self.settings.MAX_ATTEMPTS * max(1, len(ids))
            can_retry = within_total_budget and (key_error or job["attempts"] < self.settings.MAX_ATTEMPTS) and job["mode"] != "test_api"
            if key_error and not within_total_budget:
                message = (message[:320] + " · Đã hết số lượt thử trên các API key.")[:400]
            if key_error and within_total_budget and other_usable:
                state, deadline = "retry_wait", now + timedelta(seconds=1)
            elif error.kind == "rate_rpd" and can_retry:
                state = "waiting_quota"
            elif error.kind in {"server", "timeout", "rate_rpm", "rate_unknown"} and can_retry:
                state = "retry_wait"
            elif error.kind in {"invalid_json", "truncated", "empty"}:
                output_errors = conn.execute("SELECT COUNT(*) FROM api_attempts WHERE job_id=? AND error_code IN ('invalid_json','truncated','empty')", (job_id,)).fetchone()[0]
                state = "retry_wait" if can_retry and output_errors <= 1 else "needs_review"
            elif error.kind == "safety":
                state = "needs_review"
            if job["discard_result"]:
                state = "canceled"
            if state in {"waiting_quota", "retry_wait"}:
                retry_at = deadline.isoformat(timespec="microseconds")
            conn.execute("UPDATE jobs SET state=?,error_code=?,error_message=?,retry_at=?,lease_until=NULL,updated_at=?,finished_at=? WHERE id=?", (state, error.kind, message, retry_at, timestamp, None if retry_at else timestamp, job_id))

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="listing-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            delay = 2.0
            try:
                progressed = self.run_once()
                delay = 0.25 if progressed else self._idle_wait_seconds()
            except Exception as exc:
                logger.error("Worker iteration failed (%s)", type(exc).__name__)
            self._stop.wait(delay)

    def _idle_wait_seconds(self) -> float:
        """Bound idle polling while Event.wait keeps shutdown immediate."""
        now = utcnow(self.clock)
        with closing(connect(self.settings)) as conn:
            runtime = runtime_settings(conn)
            states = ("retry_wait", "waiting_quota") if runtime.get("auto_resume_after_reset", True) else ("retry_wait",)
            placeholders = ",".join("?" for _ in states)
            retry = conn.execute("SELECT MIN(retry_at) FROM jobs WHERE state IN (" + placeholders + ") AND retry_at>?", (*states, now)).fetchone()[0]
            lease = conn.execute("SELECT MIN(lease_until) FROM jobs WHERE state='running' AND lease_until>?", (now,)).fetchone()[0]
        deadlines = [parse_utc(value) for value in (retry, lease, runtime.get("backoff_until")) if value and value > now]
        remaining = min((deadline - self.clock.now_utc()).total_seconds() for deadline in deadlines) if deadlines else 2.0
        return max(0.25, min(2.0, remaining))

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()


def start_worker(*, settings: Settings, clock: Clock, pool: KeyPool | None = None, gemini_client: GeminiClient | None = None) -> Worker:
    worker = Worker(settings=settings, gemini_client=gemini_client, pool=pool, clock=clock)
    worker.start()
    return worker
