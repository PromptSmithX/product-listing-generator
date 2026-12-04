"""JSON authentication endpoints, with the single login CSRF exemption."""
from fastapi import APIRouter, Depends, Request, Response

from app.auth import SESSION_COOKIE, SESSION_SECONDS, authenticate, load_session, require_user, token_hash
from app.db import tx_immediate
from app.models import utcnow
from app.schemas import AuthResponse, LoginRequest, OkResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginRequest, request: Request, response: Response):
    user, raw_token, csrf = authenticate(payload.username, payload.password, request.client.host if request.client else "unknown", settings=request.app.state.settings, clock=request.app.state.clock)
    response.set_cookie(SESSION_COOKIE, raw_token, max_age=SESSION_SECONDS, httponly=True, secure=request.url.scheme == "https" or request.app.state.settings.cookie_secure, samesite="lax", path="/")
    response.headers["Cache-Control"] = "no-store"
    return {"user": user, "csrf_token": csrf}


@router.get("/me", response_model=AuthResponse)
def me(request: Request, response: Response, user: dict = Depends(require_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"user": user, "csrf_token": load_session(request)["csrf_token"]}


@router.post("/logout", response_model=OkResponse)
def logout(request: Request, response: Response, user: dict = Depends(require_user)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        conn.execute("UPDATE sessions SET revoked_at=? WHERE id_hash=?", (utcnow(request.app.state.clock), token_hash(request.cookies[SESSION_COOKIE])))
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=request.url.scheme == "https" or request.app.state.settings.cookie_secure)
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}
