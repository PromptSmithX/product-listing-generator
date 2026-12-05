"""Local API-key management; raw credentials never enter responses or audit logs."""
import json
import sqlite3
from contextlib import closing
from typing import Any
from uuid import uuid4
from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field

from app.auth import ApiError, require_user
from app.db import connect, tx_immediate
from app.models import utcnow
from app.paths import user_dir
from app.schemas import StrictModel
from app.services.rate_limiter import RateLimiter, runtime_settings


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/keys", dependencies=[Depends(require_user), Depends(private_response)])


class KeyUpdate(StrictModel):
    keys: list[str] = Field(max_length=1000, repr=False)


class KeyIngest(StrictModel):
    text: str = Field(max_length=1000000, repr=False)


def audit(conn: sqlite3.Connection, request: Request, user: dict[str, Any], action: str,
          entity_id: str | None = None, details: dict[str, Any] | None = None) -> None:
    """Callers supply only structural changes, never freeform secret-bearing input."""
    conn.execute("INSERT INTO audit_logs(id,actor_id,action,entity_id,sanitized_details_json,created_at) VALUES(?,?,?,?,?,?)",
                 (str(uuid4()), user["id"], action, entity_id, json.dumps(details or {}, ensure_ascii=False), utcnow(request.app.state.clock)))


def key_status(request: Request) -> dict[str, Any]:
    summary = RateLimiter(settings=request.app.state.settings, clock=request.app.state.clock, pool=request.app.state.key_pool).snapshot()
    keys = [{name: key[name] for name in ("id", "last4", "state", "used_today", "blocked_until")} for key in summary["keys"]]
    with closing(connect(request.app.state.settings)) as conn:
        runtime = runtime_settings(conn)
    settings = request.app.state.settings
    limit = min(settings.PROVIDER_RPD, max(1, int(runtime.get("APP_RPD", runtime.get("app_rpd", settings.APP_RPD)))))
    for index, key in enumerate(keys):
        used = key["used_today"] + (summary["external_used_adjustment"] if index == 0 else 0)
        key["daily_exhausted"] = used >= limit or key["blocked_until"] == summary["next_reset_at"]
    enabled = [key for key in keys if key["state"] != "disabled"]
    return {"keys": keys, "count": len(keys), "all_daily_exhausted": bool(enabled) and all(key["daily_exhausted"] for key in enabled)}


@router.get("")
def get_key(request: Request):
    return key_status(request)


def key_pool_mutation(request, user, action, operation, ident=None):
    pool = request.app.state.key_pool
    pool.env_path = Path(getattr(request.app.state, "env_path", user_dir() / ".env"))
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


@router.put("")
def update_key(body: KeyUpdate, request: Request, user: dict[str, Any] = Depends(require_user)):
    key_pool_mutation(request, user, "apikey.replace", lambda pool: pool.replace(body.keys))
    return key_status(request)


@router.post("/ingest")
def ingest_keys(body: KeyIngest, request: Request, user: dict[str, Any] = Depends(require_user)):
    return key_pool_mutation(request, user, "apikey.ingest", lambda pool: pool.ingest_text(body.text))


@router.delete("/{key_id}")
def delete_key(key_id: str, request: Request, user: dict[str, Any] = Depends(require_user)):
    key_pool_mutation(request, user, "apikey.delete", lambda pool: pool.remove(key_id), key_id)
    return key_status(request)


@router.post("/{key_id}/reset")
def reset_key(key_id: str, request: Request, user: dict[str, Any] = Depends(require_user)):
    key_pool_mutation(request, user, "apikey.reset", lambda pool: pool.reset(key_id), key_id)
    return key_status(request)
