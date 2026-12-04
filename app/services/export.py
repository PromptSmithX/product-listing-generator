"""T3 owns safe approved-current export selection and CSV/XLSX/JSON encoding."""
from typing import Any, Literal
from app.clock import Clock
from app.config import Settings

ExportFormat = Literal["csv", "xlsx", "json"]


def sanitize_cell(value: str) -> str:
    """Prefix apostrophe for formula/control-leading text after whitespace checks;
    never alter persisted listing values.
    """
    raise NotImplementedError


def select_export_rows(*, user: dict[str, Any], filters: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    """Ownership enforced, approved-current/nonstale by default. include_drafts is
    explicit; include status. Never return filesystem paths/private prompts/keys.
    """
    raise NotImplementedError


def render_csv(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes:
    """UTF-8 BOM, QUOTE_ALL RFC4180, multiline quoting, formula defense all cells."""
    raise NotImplementedError


def render_xlsx(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes:
    """One product per row, all user/model cells explicit text, SKU zeros retained."""
    raise NotImplementedError


def render_json(rows: list[dict[str, Any]]) -> bytes:
    """UTF-8 JSON array, tags remain array, Unicode preserved."""
    raise NotImplementedError


def preview_export(*, user: dict[str, Any], filters: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Return columns, first five rows, full row_count, include_drafts; no model call."""
    raise NotImplementedError


def create_export(*, user: dict[str, Any], filters: dict[str, Any], format: ExportFormat, settings: Settings, clock: Clock) -> dict[str, Any]:
    """Write UUID-named export under DATA_DIR/exports, persist history, return public
    export metadata/download URL; owner-checked download, no absolute path in JSON.
    """
    raise NotImplementedError
