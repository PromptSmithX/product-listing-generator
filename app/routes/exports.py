"""Export preview, history and authenticated downloads; no provider calls."""
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field

from app.auth import ApiError, require_user
from app.db import connect
from app.schemas import StrictModel
from app.services.export import create_export, open_local_exports, preview_export, save_local_export, serialize_export
from app.services.images import safe_data_path

router = APIRouter()
MIME = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "json": "application/json"}


class ExportFilters(StrictModel):
    product_ids: list[str] | None = Field(default=None, max_length=10000)
    include_drafts: bool = False
    owner_id: str | None = None


class ExportRequest(StrictModel):
    format: Literal["csv", "xlsx", "json"]
    filters: ExportFilters = Field(default_factory=ExportFilters)
    save_local: bool = False


class OpenFolderRequest(StrictModel):
    pass


@router.post("/api/exports/open-folder")
def open_export_folder(body: OpenFolderRequest, user: dict = Depends(require_user)):
    open_local_exports()
    return {"ok": True}


@router.post("/api/exports/preview")
def post_preview(body: ExportFilters, request: Request, user: dict = Depends(require_user)):
    return preview_export(user=user, filters=body.model_dump(), settings=request.app.state.settings)


@router.get("/api/exports/preview")
def get_preview(request: Request, product_ids: list[str] | None = Query(None), include_drafts: bool = False,
                owner_id: str | None = None, user: dict = Depends(require_user)):
    return preview_export(user=user, filters=ExportFilters(product_ids=product_ids, include_drafts=include_drafts, owner_id=owner_id).model_dump(), settings=request.app.state.settings)


@router.post("/api/exports", status_code=201)
def post_export(body: ExportRequest, request: Request, user: dict = Depends(require_user)):
    result = create_export(user=user, filters=body.filters.model_dump(), format=body.format, settings=request.app.state.settings, clock=request.app.state.clock)
    if body.save_local:
        result["saved_path"] = str(save_local_export(result, settings=request.app.state.settings, clock=request.app.state.clock))
    return result


@router.get("/api/exports")
def list_exports(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                 owner_id: str | None = None, user: dict = Depends(require_user)):
    if user["role"] != "admin" and owner_id is not None:
        raise ApiError(403, "forbidden", "Owner filter is restricted to administrators.")
    owner = owner_id if user["role"] == "admin" else user["id"]
    with closing(connect(request.app.state.settings)) as conn:
        count = conn.execute("SELECT COUNT(*) FROM exports WHERE (? IS NULL OR user_id=?)", (owner, owner)).fetchone()[0]
        rows = conn.execute("SELECT * FROM exports WHERE (? IS NULL OR user_id=?) ORDER BY created_at DESC,id ASC LIMIT ? OFFSET ?", (owner, owner, page_size, (page - 1) * page_size)).fetchall()
    return {"items": [serialize_export(row) for row in rows], "total": count, "page": page, "page_size": page_size}


@router.get("/api/exports/{export_id}/download")
def download_export(export_id: str, request: Request, user: dict = Depends(require_user)):
    settings = request.app.state.settings
    with closing(connect(settings)) as conn:
        row = conn.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
    if row is None or (user["role"] != "admin" and row["user_id"] != user["id"]):
        raise ApiError(404, "export_not_found", "Export not found.")
    filename = row["filename"]
    if filename != f'{row["id"]}.{row["format"]}':
        raise ApiError(404, "export_not_found", "Export not found.")
    path = safe_data_path("exports/" + filename, settings=settings)
    if not path.is_file():
        raise ApiError(404, "export_not_found", "Export not found.")
    return FileResponse(path, filename=filename, media_type=MIME[row["format"]], headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
