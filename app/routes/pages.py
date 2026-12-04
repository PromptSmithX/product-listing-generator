"""Authenticated HTML shells. Secrets and private prompts never enter context."""
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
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
            "upload_request_files": settings.upload_request_files}


@router.get("/login", include_in_schema=False)
def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context=page_context(request, None), headers={"Cache-Control": "no-store"})


@router.get("/", include_in_schema=False)
def workspace_page(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request=request, name="workspace.html", context=page_context(request, user), headers={"Cache-Control": "no-store"})


@router.get("/admin", include_in_schema=False)
def admin_page(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    allowed = user["role"] == "admin"
    return templates.TemplateResponse(request=request, name="admin.html" if allowed else "forbidden.html",
                                      context=page_context(request, user), status_code=200 if allowed else 403,
                                      headers={"Cache-Control": "no-store"})
