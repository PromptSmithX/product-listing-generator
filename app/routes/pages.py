"""Local HTML shells. Templates receive only public settings and the launch token."""
from typing import Any

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from app.auth import current_user
from app.config import ROOT_DIR

router = APIRouter()
templates = Jinja2Templates(directory=str(ROOT_DIR / "app/templates"))


def page_context(request: Request, user: dict[str, Any] | None) -> dict[str, Any]:
    settings = request.app.state.settings
    return {"user": user, "model": settings.GEMINI_MODEL, "mock": settings.GEMINI_MOCK,
            "app_rpm": settings.APP_RPM, "app_rpd": settings.APP_RPD,
            "max_files_per_upload": settings.MAX_FILES_PER_UPLOAD,
            "csrf_token": request.app.state.csrf_token,
            "upload_request_files": settings.upload_request_files}


@router.get("/", include_in_schema=False)
def workspace_page(request: Request):
    return templates.TemplateResponse(request=request, name="workspace.html", context=page_context(request, current_user(request)), headers={"Cache-Control": "no-store"})


@router.get("/admin", include_in_schema=False)
def admin_page(request: Request):
    return templates.TemplateResponse(request=request, name="admin.html", context=page_context(request, current_user(request)), headers={"Cache-Control": "no-store"})
