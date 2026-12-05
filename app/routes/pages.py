"""The single local staff screen, with public settings and the launch token."""
from typing import Any

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from app.config import ROOT_DIR

router = APIRouter()
templates = Jinja2Templates(directory=str(ROOT_DIR / "app/templates"))


def page_context(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    return {"mock": settings.GEMINI_MOCK,
            "desktop": bool(getattr(request.app.state, "desktop", False)),
            "max_files_per_upload": settings.MAX_FILES_PER_UPLOAD,
            "csrf_token": request.app.state.csrf_token,
            "upload_request_files": settings.upload_request_files}


@router.get("/", include_in_schema=False)
def workspace_page(request: Request):
    return templates.TemplateResponse(request=request, name="workspace.html", context=page_context(request), headers={"Cache-Control": "no-store"})
