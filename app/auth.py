"""Argon2id credentials and revocable, hashed opaque sessions."""
import hashlib
import secrets
from contextlib import closing
from datetime import timedelta
from typing import Any
from uuid import uuid4

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request

from app.clock import Clock
from app.config import Settings
from app.db import connect, tx_immediate
from app.models import Role, parse_utc, utcnow

SESSION_COOKIE = "plg_session"
SESSION_SECONDS = 12 * 60 * 60
PASSWORD_HASHER = PasswordHasher(type=Type.ID)
_DUMMY_HASH = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))


class ApiError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code, detail={"code": code, "message": message})


def hash_password(password: str) -> str:
    if len(password) < 10 or len(password) > 1024:
        raise ValueError("Password must contain 10 to 1024 characters")
    return PASSWORD_HASHER.hash(password)


def verify_password(password: str, encoded: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_user(row: Any) -> dict[str, Any]:
    return {"id": row["id"], "username": row["username"], "role": row["role"], "active": bool(row["active"])}


def create_user(username: str, password: str, role: Role | str = Role.staff, *, settings: Settings, clock: Clock) -> dict[str, Any]:
    username = username.strip().casefold()
    if not username or len(username) > 128:
        raise ValueError("Username must contain 1 to 128 characters")
    role = Role(role)
    encoded = hash_password(password)
    user_id = str(uuid4())
    with tx_immediate(settings=settings) as conn:
        conn.execute("INSERT INTO users(id,username,password_hash,role,active,created_at) VALUES(?,?,?,?,1,?)", (user_id, username, encoded, role.value, utcnow(clock)))
    return {"id": user_id, "username": username, "role": role.value, "active": True}


def authenticate(username: str, password: str, ip: str, *, settings: Settings, clock: Clock) -> tuple[dict[str, Any], str, str]:
    """Return public user, raw cookie, CSRF; same failure for unknown/disabled/bad password."""
    username = username.strip().casefold()
    with closing(connect(settings)) as conn:
        user = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    valid = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
    now = utcnow(clock)
    cutoff = (clock.now_utc() - timedelta(minutes=15)).isoformat(timespec="microseconds")
    success = valid and user is not None and bool(user["active"])
    raw_token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    limited = False
    with tx_immediate(settings=settings) as conn:
        failures = conn.execute("SELECT count(*) FROM login_attempts WHERE username=? AND ip=? AND succeeded=0 AND created_at>?", (username, ip, cutoff)).fetchone()[0]
        limited = failures >= 10
        # Re-read active under lock: disabling a user while password verification ran wins.
        current = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone() if user else None
        success = success and current is not None and bool(current["active"]) and current["password_hash"] == user["password_hash"]
        if not limited:
            conn.execute("INSERT INTO login_attempts(username,ip,succeeded,created_at) VALUES(?,?,?,?)", (username, ip, int(success), now))
        if success and not limited:
            expiry = (clock.now_utc() + timedelta(seconds=SESSION_SECONDS)).isoformat(timespec="microseconds")
            conn.execute("INSERT INTO sessions(id_hash,csrf_token,user_id,expires_at,created_at) VALUES(?,?,?,?,?)", (token_hash(raw_token), csrf, user["id"], expiry, now))
            if PASSWORD_HASHER.check_needs_rehash(user["password_hash"]):
                conn.execute("UPDATE users SET password_hash=? WHERE id=?", (PASSWORD_HASHER.hash(password), user["id"]))
    if limited:
        raise ApiError(429, "login_rate_limited", "Unable to sign in. Try again later.")
    if not success:
        raise ApiError(401, "invalid_credentials", "Invalid username or password.")
    return public_user(current), raw_token, csrf


def load_session(request: Request) -> dict[str, Any] | None:
    """Recheck user.active and session expiration on every HTTP request."""
    if hasattr(request.state, "auth_session"):
        return request.state.auth_session
    raw = request.cookies.get(SESSION_COOKIE)
    session = None
    if raw and len(raw) <= 256:
        with closing(connect(request.app.state.settings)) as conn:
            row = conn.execute(
                "SELECT s.*,u.id,u.username,u.role,u.active FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id_hash=? AND s.revoked_at IS NULL AND u.active=1",
                (token_hash(raw),),
            ).fetchone()
        if row and parse_utc(row["expires_at"]) > request.app.state.clock.now_utc():
            session = dict(row)
    request.state.auth_session = session
    return session


def current_user(request: Request) -> dict[str, Any] | None:
    session = load_session(request)
    return public_user(session) if session else None


def require_user(user: dict[str, Any] | None = Depends(current_user)) -> dict[str, Any]:
    if user is None:
        raise ApiError(401, "authentication_required", "Sign in to continue.")
    return user


def require_admin(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if user["role"] != Role.admin:
        raise ApiError(403, "admin_required", "Administrator access required.")
    return user


def enforce_csrf(request: Request) -> None:
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"} or request.url.path == "/api/auth/login":
        return
    session = load_session(request)
    if session is None:
        raise ApiError(401, "authentication_required", "Sign in to continue.")
    supplied = request.headers.get("X-CSRF-Token", "")
    if not supplied.isascii() or not secrets.compare_digest(supplied, session["csrf_token"]):
        raise ApiError(403, "csrf_failed", "Invalid CSRF token.")
