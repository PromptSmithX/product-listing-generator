"""Local identity and per-launch CSRF protection; no passwords or cookies."""
import secrets
from typing import Any

from fastapi import Depends, HTTPException, Request


class ApiError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code, detail={"code": code, "message": message})


def public_user(row: Any) -> dict[str, Any]:
    return {"id": row["id"], "username": row["username"], "role": row["role"], "active": bool(row["active"])}


def current_user(request: Request) -> dict[str, Any]:
    return request.app.state.local_user


def require_user(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return user


def require_admin(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return user


def enforce_csrf(request: Request) -> None:
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    supplied = request.headers.get("X-CSRF-Token", "")
    if not supplied.isascii() or not secrets.compare_digest(supplied, request.app.state.csrf_token):
        raise ApiError(403, "csrf_failed", "Token khởi chạy không hợp lệ. Mở lại ứng dụng.")
