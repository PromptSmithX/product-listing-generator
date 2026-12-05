"""Expose the fixed local user and launch token to the existing UI."""
from fastapi import APIRouter, Depends, Request, Response

from app.auth import require_user
from app.schemas import AuthResponse

router = APIRouter(prefix="/api/auth", tags=["local"])


@router.get("/me", response_model=AuthResponse)
def me(request: Request, response: Response, user: dict = Depends(require_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"user": user, "csrf_token": request.app.state.csrf_token}
