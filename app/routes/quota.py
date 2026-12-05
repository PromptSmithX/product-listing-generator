"""Local quota estimates only; polling never contacts Google."""
from fastapi import APIRouter, Depends, Request
from app.auth import require_user
from app.services.rate_limiter import RateLimiter

router = APIRouter()


@router.get("/api/quota")
def quota(request: Request, user=Depends(require_user)):
    summary = RateLimiter(settings=request.app.state.settings, clock=request.app.state.clock, pool=request.app.state.key_pool).snapshot(user_id=user["id"])
    summary["worker_running"] = bool(getattr(request.app.state, "worker_running", False))
    return summary
