"""Authenticated durable job operations; no provider calls in request handlers."""
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from app.auth import ApiError, require_user
from app.db import connect
from app.models import JobState
from app.schemas import StrictModel
from app.services.queue import cancel_job, enqueue_jobs, retry_job, serialize_job

router = APIRouter()


class EnqueueRequest(StrictModel):
    product_ids: list[str] = Field(min_length=1, max_length=100)
    mode: Literal["generate_all", "refresh_from_title"] = "generate_all"
    idempotency_key: str = Field(min_length=1, max_length=256)
    force: bool = False
    confirm_quota: bool = False


class RetryRequest(StrictModel):
    confirm_quota: bool = False


class CancelRequest(StrictModel):
    pass


@router.post("/api/jobs", status_code=202)
def enqueue(body: EnqueueRequest, request: Request, user=Depends(require_user)):
    if (body.force or body.mode == "refresh_from_title") and not body.confirm_quota:
        raise ApiError(422, "confirmation_required", "Confirm quota use before this action.")
    rows = enqueue_jobs(product_ids=body.product_ids, user=user, mode=body.mode, idempotency_key=body.idempotency_key,
                        force=body.force, settings=request.app.state.settings, clock=request.app.state.clock)
    return {"items": [serialize_job(row) for row in rows], "accepted": len(rows)}


@router.get("/api/jobs")
def list_jobs(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
              state: JobState | None = None, product_id: str | None = None, owner_id: str | None = None, user=Depends(require_user)):
    if owner_id is not None and user["role"] != "admin":
        raise ApiError(403, "admin_required", "Owner filters require administrator access.")
    conditions, values = [], []
    if user["role"] != "admin" or owner_id is not None:
        conditions.append("user_id=?")
        values.append(owner_id if user["role"] == "admin" else user["id"])
    if state is not None:
        conditions.append("state=?")
        values.append(state.value)
    if product_id is not None:
        conditions.append("product_id=?")
        values.append(product_id)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    with closing(connect(request.app.state.settings)) as conn:
        if product_id is not None and user["role"] != "admin":
            product = conn.execute("SELECT owner_id FROM products WHERE id=?", (product_id,)).fetchone()
            if product is None or product["owner_id"] != user["id"]:
                raise ApiError(404, "product_not_found", "Product was not found.")
        total = conn.execute("SELECT COUNT(*) FROM jobs" + where, values).fetchone()[0]
        rows = conn.execute("SELECT * FROM jobs" + where + " ORDER BY created_at DESC,id ASC LIMIT ? OFFSET ?", (*values, page_size, (page-1)*page_size)).fetchall()
    return {"items": [serialize_job(row) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request, user=Depends(require_user)):
    with closing(connect(request.app.state.settings)) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or (user["role"] != "admin" and row["user_id"] != user["id"]):
            raise ApiError(404, "job_not_found", "Job was not found.")
        return serialize_job(row)


@router.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str, body: CancelRequest, request: Request, user=Depends(require_user)):
    return serialize_job(cancel_job(job_id, user=user, settings=request.app.state.settings, clock=request.app.state.clock))


@router.post("/api/jobs/{job_id}/retry")
def retry(job_id: str, body: RetryRequest, request: Request, user=Depends(require_user)):
    if not body.confirm_quota:
        raise ApiError(422, "confirmation_required", "Confirm quota use before retrying.")
    return serialize_job(retry_job(job_id, user=user, settings=request.app.state.settings, clock=request.app.state.clock))
