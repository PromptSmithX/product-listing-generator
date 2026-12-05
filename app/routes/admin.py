"""Administrator controls; immutable content versions and sanitized audit records."""
import csv
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import date
from io import StringIO
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from dotenv.parser import parse_stream
from pydantic import Field, ValidationError

from app.auth import ApiError, create_user, hash_password, public_user, require_admin
from app.config import ROOT_DIR, Settings
from app.db import connect, tx_immediate
from app.models import utcnow
from app.schemas import ProfileConstraints, StrictModel
from app.services import prompts, queue
from app.services.rate_limiter import RateLimiter

def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), Depends(private_response)])
# Match BaseSettings' default dotenv path in the host process working directory.
ENV_PATH = Path(".env").resolve()


class UserCreate(StrictModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=10, max_length=1024, repr=False)
    role: Literal["staff", "admin"] = "staff"


class UserPatch(StrictModel):
    active: bool | None = None
    role: Literal["staff", "admin"] | None = None


class PasswordReset(StrictModel):
    password: str = Field(min_length=10, max_length=1024, repr=False)


class SettingsPatch(StrictModel):
    app_rpm: int | None = Field(default=None, gt=0, strict=True)
    app_rpd: int | None = Field(default=None, gt=0, strict=True)
    gemini_tpm_limit: int | None = Field(default=None, gt=0, strict=True)
    per_user_daily_cap: int | None = Field(default=None, gt=0, strict=True)
    retention_days: int | None = Field(default=None, gt=0, strict=True)
    auto_resume_after_reset: bool | None = None
    external_used_adjustment: dict[str, Annotated[int, Field(strict=True, ge=0)]] | None = None
    adjustment_reason: Literal["ai_studio_usage", "shared_project_usage", "manual_reconciliation"] | None = None


class ProfileCreate(StrictModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    language: str = Field(min_length=1, max_length=64)
    constraints: ProfileConstraints
    prompt_version_id: str


class PromptCreate(StrictModel):
    preset_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=100000)


class PromptPreview(StrictModel):
    text: str = Field(max_length=100000)
    profile_id: str
    profile_version: int = Field(gt=0)


class KeyUpdate(StrictModel):
    keys: list[str] = Field(max_length=1000, repr=False)


class KeyIngest(StrictModel):
    text: str = Field(max_length=1000000, repr=False)


class ResumeRequest(StrictModel):
    reset_circuit: bool = False


class TestRequest(StrictModel):
    idempotency_key: str = Field(min_length=1, max_length=128)
    confirm_quota: bool = False


class EmptyRequest(StrictModel):
    pass


def audit(conn: sqlite3.Connection, request: Request, user: dict[str, Any], action: str,
          entity_id: str | None = None, details: dict[str, Any] | None = None) -> None:
    """Callers supply only structural changes, never freeform secret-bearing input."""
    conn.execute("INSERT INTO audit_logs(id,actor_id,action,entity_id,sanitized_details_json,created_at) VALUES(?,?,?,?,?,?)",
                 (str(uuid4()), user["id"], action, entity_id, json.dumps(details or {}, ensure_ascii=False), utcnow(request.app.state.clock)))


def runtime(conn: sqlite3.Connection) -> dict[str, Any]:
    return {row["key"]: json.loads(row["value_json"]) for row in conn.execute("SELECT * FROM app_settings")}


def put_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT INTO app_settings(key,value_json) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (key, json.dumps(value)))


def envelope(items: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def profile_wire(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "version": row["version"], "name": row["name"], "language": row["language"],
            "constraints": json.loads(row["constraints_json"]), "prompt_version_id": row["prompt_version_id"], "active": bool(row["active"])}


@router.get("/users")
def users(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100)):
    with closing(connect(request.app.state.settings)) as conn:
        total = conn.execute("SELECT count(*) FROM users").fetchone()[0]
        items = [public_user(r) for r in conn.execute("SELECT * FROM users ORDER BY created_at DESC,id ASC LIMIT ? OFFSET ?", (page_size, (page - 1) * page_size))]
    return envelope(items, total, page, page_size)


@router.post("/users", status_code=201)
def add_user(body: UserCreate, request: Request, user: dict[str, Any] = Depends(require_admin)):
    try:
        result = create_user(body.username, body.password, body.role, settings=request.app.state.settings, clock=request.app.state.clock)
    except sqlite3.IntegrityError:
        raise ApiError(409, "duplicate_username", "Tên tài khoản đã tồn tại.") from None
    except ValueError:
        raise ApiError(422, "invalid_user", "Thông tin tài khoản không hợp lệ.") from None
    with tx_immediate(settings=request.app.state.settings) as conn:
        audit(conn, request, user, "user.create", result["id"], {"role": body.role})
    return result


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch, request: Request, user: dict[str, Any] = Depends(require_admin)):
    changes = body.model_dump(exclude_unset=True)
    if not changes or any(value is None for value in changes.values()):
        raise ApiError(422, "invalid_user", "Cần thay đổi hợp lệ.")
    with tx_immediate(settings=request.app.state.settings) as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise ApiError(404, "user_not_found", "Không tìm thấy tài khoản.")
        active, role = changes.get("active", bool(row["active"])), changes.get("role", row["role"])
        if user_id == user["id"] and not active:
            raise ApiError(409, "self_disable", "Không thể khóa tài khoản đang sử dụng.")
        if row["active"] and row["role"] == "admin" and (not active or role != "admin"):
            if conn.execute("SELECT count(*) FROM users WHERE active=1 AND role='admin'").fetchone()[0] <= 1:
                raise ApiError(409, "last_admin", "Phải giữ ít nhất một quản trị viên hoạt động.")
        conn.execute("UPDATE users SET active=?,role=? WHERE id=?", (int(active), role, user_id))
        if not active:
            conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (utcnow(request.app.state.clock), user_id))
        audit(conn, request, user, "user.update", user_id, changes)
        return public_user(conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: str, body: PasswordReset, request: Request, user: dict[str, Any] = Depends(require_admin)):
    encoded = hash_password(body.password)
    with tx_immediate(settings=request.app.state.settings) as conn:
        if conn.execute("UPDATE users SET password_hash=? WHERE id=?", (encoded, user_id)).rowcount == 0:
            raise ApiError(404, "user_not_found", "Không tìm thấy tài khoản.")
        conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (utcnow(request.app.state.clock), user_id))
        audit(conn, request, user, "user.reset_password", user_id)
    return {"ok": True}


def settings_wire(settings: Settings, stored: dict[str, Any]) -> dict[str, Any]:
    return {"provider_rpm": settings.PROVIDER_RPM, "provider_rpd": settings.PROVIDER_RPD,
            "app_rpm": min(stored.get("APP_RPM", settings.APP_RPM), settings.PROVIDER_RPM),
            "app_rpd": min(stored.get("APP_RPD", settings.APP_RPD), settings.PROVIDER_RPD),
            "gemini_tpm_limit": stored.get("GEMINI_TPM_LIMIT", settings.GEMINI_TPM_LIMIT),
            "per_user_daily_cap": stored.get("per_user_daily_cap"), "retention_days": stored.get("retention_days", 30),
            "auto_resume_after_reset": stored.get("auto_resume_after_reset", True),
            "external_used_adjustment": stored.get("external_used_adjustment", {}), "model": settings.GEMINI_MODEL, "mock": settings.GEMINI_MOCK}


@router.get("/settings")
def get_settings(request: Request):
    with closing(connect(request.app.state.settings)) as conn:
        return settings_wire(request.app.state.settings, runtime(conn))


@router.patch("/settings")
def change_settings(body: SettingsPatch, request: Request, user: dict[str, Any] = Depends(require_admin)):
    settings = request.app.state.settings
    changes = body.model_dump(exclude_unset=True)
    with tx_immediate(settings=settings) as conn:
        stored = runtime(conn)
        merged = {**settings_wire(settings, stored), **changes}
        if any(merged[name] is None for name in ("app_rpm", "app_rpd", "auto_resume_after_reset", "external_used_adjustment")):
            raise ApiError(422, "invalid_settings", "Giá trị cài đặt không hợp lệ.")
        if merged["per_user_daily_cap"] is not None and merged["per_user_daily_cap"] > merged["app_rpd"]:
            raise ApiError(422, "invalid_settings", "Giới hạn người dùng vượt APP_RPD.")
        adjustments = dict(stored.get("external_used_adjustment", {}))
        for day, value in (changes.get("external_used_adjustment") or {}).items():
            try:
                valid_date = date.fromisoformat(day).isoformat() == day
            except ValueError:
                valid_date = False
            if not valid_date or value < adjustments.get(day, 0):
                raise ApiError(422, "adjustment_decrease", "Điều chỉnh phải là ngày hợp lệ và chỉ được tăng.")
            adjustments[day] = value
        merged["external_used_adjustment"] = adjustments
        values = {name: getattr(settings, name) for name in Settings.model_fields}
        values.update(APP_RPM=merged["app_rpm"], APP_RPD=merged["app_rpd"], GEMINI_TPM_LIMIT=merged["gemini_tpm_limit"])
        try:
            Settings(_env_file=None, **values)
        except (ValidationError, ValueError):
            raise ApiError(422, "invalid_settings", "Giới hạn ứng dụng không được vượt quota nhà cung cấp.") from None
        for name in ("app_rpm", "app_rpd", "gemini_tpm_limit", "per_user_daily_cap", "retention_days", "auto_resume_after_reset", "external_used_adjustment"):
            if name in changes:
                put_setting(conn, name.upper() if name in {"app_rpm", "app_rpd", "gemini_tpm_limit"} else name, merged[name])
        safe = dict(changes)
        if "external_used_adjustment" in changes:
            safe["adjustment_reason"] = body.adjustment_reason or "manual_reconciliation"
        audit(conn, request, user, "settings.update", details=safe)
        # Preserve object identity: the running limiter and worker reference this instance.
        settings.APP_RPM, settings.APP_RPD, settings.GEMINI_TPM_LIMIT = merged["app_rpm"], merged["app_rpd"], merged["gemini_tpm_limit"]
    return settings_wire(settings, merged)


@router.get("/presets")
def get_presets(request: Request):
    with closing(connect(request.app.state.settings)) as conn:
        return {"items": [profile_wire(r) for r in conn.execute("SELECT * FROM marketplace_profiles ORDER BY id,version DESC")]}


def checked_prompt(text: str, profile: ProfileConstraints) -> tuple[str, list[str]]:
    errors = prompts.detect_conflicts(text, profile)
    try:
        composed = prompts.compose_prompt(business_prompt=text, profile=profile, marketplace=profile.id, language=profile.language)
    except (ValueError, ApiError):
        return "", list(dict.fromkeys([*errors, "Biến mẫu hoặc ràng buộc prompt không hợp lệ."]))
    return composed, errors


@router.post("/presets", status_code=201)
def save_profile(body: ProfileCreate, request: Request, user: dict[str, Any] = Depends(require_admin)):
    profile = body.constraints
    if (profile.id, profile.name, profile.language) != (body.id, body.name, body.language):
        raise ApiError(422, "profile_conflict", "Thông tin profile và constraints không khớp.")
    with tx_immediate(settings=request.app.state.settings) as conn:
        prompt = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (body.prompt_version_id,)).fetchone()
        if prompt is None or prompt["preset_id"] != body.id or profile.system_prompt_version != prompt["version"]:
            raise ApiError(422, "profile_conflict", "Phiên bản prompt không khớp profile.")
        _, errors = checked_prompt(prompt["text"], profile)
        if errors:
            raise ApiError(422, "prompt_conflict", "Prompt xung đột với constraints; xem bản xem trước.")
        version = conn.execute("SELECT coalesce(max(version),0)+1 FROM marketplace_profiles WHERE id=?", (body.id,)).fetchone()[0]
        conn.execute("UPDATE marketplace_profiles SET active=0 WHERE id=?", (body.id,))
        conn.execute("INSERT INTO marketplace_profiles(id,version,name,language,constraints_json,prompt_version_id,active) VALUES(?,?,?,?,?,?,1)",
                     (body.id, version, body.name, body.language, profile.model_dump_json(), body.prompt_version_id))
        audit(conn, request, user, "profile.version", body.id, {"version": version, "prompt_version_id": body.prompt_version_id})
        return profile_wire(conn.execute("SELECT * FROM marketplace_profiles WHERE id=? AND version=?", (body.id, version)).fetchone())


@router.get("/prompts")
def get_prompts(request: Request, preset_id: str | None = None):
    with closing(connect(request.app.state.settings)) as conn:
        rows = conn.execute("SELECT * FROM prompt_versions WHERE (? IS NULL OR preset_id=?) ORDER BY version DESC,id ASC", (preset_id, preset_id))
        return {"items": [dict(r) for r in rows]}


def insert_prompt(conn: sqlite3.Connection, body: PromptCreate, request: Request, user: dict[str, Any], action: str) -> dict[str, Any]:
    text = body.text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ApiError(422, "invalid_prompt", "Prompt không được để trống.")
    row = conn.execute("SELECT * FROM marketplace_profiles WHERE id=? AND active=1", (body.preset_id,)).fetchone()
    profile = ProfileConstraints.model_validate_json(row["constraints_json"]) if row else ProfileConstraints(id=body.preset_id)
    _, errors = checked_prompt(text, profile)
    if errors:
        raise ApiError(422, "prompt_conflict", "Prompt xung đột; xem trước và sửa trước khi lưu.")
    version = conn.execute("SELECT coalesce(max(version),0)+1 FROM prompt_versions WHERE preset_id=?", (body.preset_id,)).fetchone()[0]
    prompt_id = str(uuid4())
    base_hash = hashlib.sha256((ROOT_DIR / "prompts/base_guardrails.md").read_text(encoding="utf-8").encode()).hexdigest()
    conn.execute("INSERT INTO prompt_versions(id,preset_id,version,base_version,text,hash,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
                 (prompt_id, body.preset_id, version, base_hash, text, hashlib.sha256(text.encode()).hexdigest(), user["id"], utcnow(request.app.state.clock)))
    audit(conn, request, user, action, prompt_id, {"preset_id": body.preset_id, "version": version})
    return dict(conn.execute("SELECT * FROM prompt_versions WHERE id=?", (prompt_id,)).fetchone())


@router.post("/prompts", status_code=201)
def save_prompt(body: PromptCreate, request: Request, user: dict[str, Any] = Depends(require_admin)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        return insert_prompt(conn, body, request, user, "prompt.version")


@router.post("/prompts/preview")
def preview_prompt(body: PromptPreview, request: Request):
    with closing(connect(request.app.state.settings)) as conn:
        row = conn.execute("SELECT * FROM marketplace_profiles WHERE id=? AND version=?", (body.profile_id, body.profile_version)).fetchone()
    if row is None:
        raise ApiError(422, "profile_not_found", "Không tìm thấy phiên bản profile.")
    composed, errors = checked_prompt(body.text, ProfileConstraints.model_validate_json(row["constraints_json"]))
    base = (ROOT_DIR / "prompts/base_guardrails.md").read_text(encoding="utf-8")
    return {"composed_prompt": composed, "errors": errors, "base_version": hashlib.sha256(base.encode()).hexdigest()}


@router.post("/prompts/import", status_code=201)
async def import_prompt(request: Request, preset_id: str = Query(..., min_length=1, max_length=128), file: UploadFile = File(...), user: dict[str, Any] = Depends(require_admin)):
    if Path(file.filename or "").suffix.casefold() not in {".txt", ".md"}:
        raise ApiError(422, "invalid_prompt_file", "Chỉ nhận file .txt hoặc .md UTF-8.")
    raw = await file.read(400001)
    if len(raw) > 400000:
        raise ApiError(422, "invalid_prompt_file", "File prompt vượt giới hạn kích thước.")
    try:
        text = raw.decode("utf-8-sig")
        body = PromptCreate(preset_id=preset_id, text=text)
    except (UnicodeError, ValidationError):
        raise ApiError(422, "invalid_prompt_file", "Prompt phải là UTF-8 và tối đa 100000 ký tự.") from None
    with tx_immediate(settings=request.app.state.settings) as conn:
        return insert_prompt(conn, body, request, user, "prompt.import")


@router.post("/prompts/{prompt_id}/rollback", status_code=201)
def rollback_prompt(prompt_id: str, body: EmptyRequest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        row = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (prompt_id,)).fetchone()
        if row is None:
            raise ApiError(404, "prompt_not_found", "Không tìm thấy phiên bản prompt.")
        return insert_prompt(conn, PromptCreate(preset_id=row["preset_id"], text=row["text"]), request, user, "prompt.rollback")


def key_status(request: Request) -> dict[str, Any]:
    summary = RateLimiter(settings=request.app.state.settings, clock=request.app.state.clock, pool=request.app.state.key_pool).snapshot()
    keys = [{name: key[name] for name in ("id", "last4", "state", "used_today", "blocked_until")} for key in summary["keys"]]
    return {"keys": keys, "count": len(keys)}


@router.get("/apikey")
def get_key(request: Request):
    return key_status(request)


def atomic_env_key(path: Path, key: str) -> None:
    atomic_env_setting(path, "GEMINI_API_KEY", key)


def atomic_env_setting(path: Path, name: str, value: str, *, additional: dict[str, str] | None = None) -> None:
    """dotenv single-quote escaping; preserve every unrelated line byte-for-byte."""
    updates = {name: value, **(additional or {})}
    if any(key not in {"GEMINI_API_KEY", "GEMINI_API_KEYS", "GEMINI_MOCK", "APP_SECRET_KEY"} or any(c in text for c in ("\r", "\n", "\x00")) for key, text in updates.items()):
        raise ValueError("Invalid startup setting")
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_bytes().decode("utf-8") if path.exists() else ""
    newline = "\r\n" if "\r\n" in existing else "\n"
    def replacement(key):
        escaped = updates[key].replace("\\", "\\\\").replace("'", "\\'")
        return key + "='" + escaped + "'" + newline
    lines, found = [], set()
    for binding in parse_stream(StringIO(existing)):
        if binding.key in updates:
            if binding.key not in found:
                lines.append(replacement(binding.key))
                found.add(binding.key)
        else:
            lines.append(binding.original.string)
    for key in updates.keys() - found:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines.append(newline)
        lines.append(replacement(key))
    fd, temporary = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            restrict_key_file(Path(temporary))
            handle.write("".join(lines).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def restrict_key_file(path: Path) -> None:
    """Apply owner-only permissions before writing key bytes (including Windows ACLs)."""
    os.chmod(path, 0o600)
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True, creationflags=flags)
            sid = next(csv.reader(StringIO(identity.stdout)))[1]
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"], check=True, capture_output=True, creationflags=flags)
        except (subprocess.SubprocessError, IndexError, StopIteration):
            raise OSError("Unable to secure configuration file") from None


def key_pool_mutation(request, user, action, operation, ident=None):
    pool = request.app.state.key_pool
    pool.env_path = Path(getattr(request.app.state, "env_path", ENV_PATH))
    try:
        result = operation(pool)
    except KeyError:
        raise ApiError(404, "key_not_found", "Không tìm thấy API key.") from None
    except ValueError:
        raise ApiError(422, "invalid_key", "API key không hợp lệ (ít nhất 20 ký tự, không có khoảng trắng).") from None
    except OSError:
        raise ApiError(500, "key_write_failed", "Không thể ghi file cấu hình trên máy chủ.") from None
    details = {"key_ids": pool.ids()} if ident is None else {}
    with tx_immediate(settings=request.app.state.settings) as conn:
        audit(conn, request, user, action, ident, details)
    return result


@router.put("/apikey")
def update_key(body: KeyUpdate, request: Request, user: dict[str, Any] = Depends(require_admin)):
    key_pool_mutation(request, user, "apikey.replace", lambda pool: pool.replace(body.keys))
    return key_status(request)


@router.post("/apikeys/ingest")
def ingest_keys(body: KeyIngest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    return key_pool_mutation(request, user, "apikey.ingest", lambda pool: pool.ingest_text(body.text))


@router.delete("/apikeys/{key_id}")
def delete_key(key_id: str, request: Request, user: dict[str, Any] = Depends(require_admin)):
    key_pool_mutation(request, user, "apikey.delete", lambda pool: pool.remove(key_id), key_id)
    return key_status(request)


@router.post("/apikeys/{key_id}/reset")
def reset_key(key_id: str, request: Request, user: dict[str, Any] = Depends(require_admin)):
    key_pool_mutation(request, user, "apikey.reset", lambda pool: pool.reset(key_id), key_id)
    return key_status(request)


def queue_change(request: Request, user: dict[str, Any], *, paused: bool | None = None, reset: bool = False) -> dict[str, bool]:
    with tx_immediate(settings=request.app.state.settings) as conn:
        if paused is not None:
            put_setting(conn, "queue_paused", paused)
            put_setting(conn, "queue_pause_reason", "manual" if paused else None)
        if reset:
            put_setting(conn, "circuit_open", False)
            put_setting(conn, "consecutive_errors", 0)
        state = runtime(conn)
        audit(conn, request, user, "queue.reset_circuit" if paused is None else ("queue.pause" if paused else "queue.resume"), details={"reset_circuit": reset})
    return {"queue_paused": bool(state.get("queue_paused")), "circuit_open": bool(state.get("circuit_open"))}


@router.post("/queue/pause")
def pause_queue(body: EmptyRequest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    return queue_change(request, user, paused=True)


@router.post("/queue/resume")
def resume_queue(body: ResumeRequest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    return queue_change(request, user, paused=False, reset=body.reset_circuit)


@router.post("/queue/reset-circuit")
def reset_circuit(body: EmptyRequest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    return queue_change(request, user, reset=True)


@router.post("/test-api", status_code=202)
def test_api(body: TestRequest, request: Request, user: dict[str, Any] = Depends(require_admin)):
    if not body.confirm_quota:
        raise ApiError(422, "quota_confirmation_required", "Xác nhận sử dụng 1 request.")
    jobs = queue.enqueue_jobs(product_ids=[], user=user, mode="test_api", idempotency_key=body.idempotency_key,
                              settings=request.app.state.settings, clock=request.app.state.clock)
    with tx_immediate(settings=request.app.state.settings) as conn:
        audit(conn, request, user, "api.test", jobs[0]["id"])
    return {"job": public_job(jobs[0])}


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """Service rows may contain snapshots; expose only the exact HTTP contract."""
    result = job.get("result") or job.get("result_json")
    if isinstance(result, str):
        result = json.loads(result)
    if result:
        result = {"revision_id": result.get("revision_id"), "source": result.get("source", "gemini"), "superseded": bool(result.get("superseded", False))}
    keys = ("id", "user_id", "product_id", "base_revision_id", "mode", "state", "attempts", "retry_at", "lease_until", "error_code", "error_message", "created_at", "updated_at", "started_at", "finished_at")
    return {**{key: job.get(key) for key in keys}, "discard_result": bool(job.get("discard_result", False)), "result": result or None}


@router.get("/audit")
def audit_history(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), actor_id: str | None = None, action: str | None = None):
    where = " WHERE (? IS NULL OR actor_id=?) AND (? IS NULL OR action=?)"
    args = (actor_id, actor_id, action, action)
    with closing(connect(request.app.state.settings)) as conn:
        total = conn.execute("SELECT count(*) FROM audit_logs" + where, args).fetchone()[0]
        rows = conn.execute("SELECT * FROM audit_logs" + where + " ORDER BY created_at DESC,id ASC LIMIT ? OFFSET ?", (*args, page_size, (page - 1) * page_size))
        items = [{"id": r["id"], "actor_id": r["actor_id"], "action": r["action"], "entity_id": r["entity_id"], "details": json.loads(r["sanitized_details_json"]), "created_at": r["created_at"]} for r in rows]
    return envelope(items, total, page, page_size)


@router.get("/exports")
def export_history(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100)):
    with closing(connect(request.app.state.settings)) as conn:
        total = conn.execute("SELECT count(*) FROM exports").fetchone()[0]
        rows = conn.execute("SELECT * FROM exports ORDER BY created_at DESC,id ASC LIMIT ? OFFSET ?", (page_size, (page - 1) * page_size))
        items = [{"id": r["id"], "user_id": r["user_id"], "format": r["format"], "filters": json.loads(r["filters_json"]), "row_count": r["row_count"], "filename": r["filename"], "created_at": r["created_at"], "download_url": f"/api/exports/{r['id']}/download"} for r in rows]
    return envelope(items, total, page, page_size)


@router.get("/overview")
def overview(request: Request, user: dict[str, Any] = Depends(require_admin)):
    quota = RateLimiter(settings=request.app.state.settings, clock=request.app.state.clock, pool=request.app.state.key_pool).snapshot(user_id=user["id"])
    quota["worker_running"] = bool(getattr(request.app.state, "worker_running", False))
    with closing(connect(request.app.state.settings)) as conn:
        counts = {r["state"]: r["n"] for r in conn.execute("SELECT state,count(*) n FROM jobs GROUP BY state")}
        by_user = [dict(r) for r in conn.execute("SELECT u.id user_id,u.username,j.state,count(*) count FROM jobs j JOIN users u ON u.id=j.user_id GROUP BY u.id,j.state ORDER BY u.username,j.state")]
        # Worker messages contain only bounded, redacted provider diagnostics.
        errors = [dict(r) for r in conn.execute("SELECT id,user_id,state,error_code,error_message,updated_at FROM jobs WHERE error_code IS NOT NULL ORDER BY updated_at DESC,id LIMIT 20")]
    return {"quota": quota, "queue_counts": counts, "jobs_by_user": by_user, "recent_errors": errors}
