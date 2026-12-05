"""Approved-current listing selection and safe portable exports."""
import csv
import json
import os
import shutil
from contextlib import closing
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from openpyxl import Workbook

from app.auth import ApiError
from app.clock import Clock
from app.config import Settings
from app.db import connect, tx_immediate
from app.models import utcnow
from app.paths import user_dir
from app.services.images import safe_data_path

ExportFormat = Literal["csv", "xlsx", "json"]
COLUMNS = ["sku", "image_filename", "title", "description", "tags", "marketplace", "language", "status", "created_by", "updated_at", "warnings"]


def local_exports_dir() -> Path:
    return user_dir() / "exports"


def open_local_exports() -> None:
    """Open only the app's fixed export directory, without accepting a path."""
    if os.name != "nt":
        return
    try:
        directory = local_exports_dir()
        directory.mkdir(parents=True, exist_ok=True)
        os.startfile(str(directory.resolve()))
    except OSError:
        raise ApiError(500, "export_folder_failed", "Không mở được thư mục. Hãy mở thư mục exports cạnh ứng dụng.") from None


def save_local_export(result: dict[str, Any], *, settings: Settings, clock: Clock) -> Path:
    """Desktop download fallback: copy a server-created file beside the app."""
    filename = result["filename"]
    if filename != f'{result["id"]}.{result["format"]}':
        raise ApiError(404, "export_not_found", "Không tìm thấy file Excel.")
    source = safe_data_path("exports/" + filename, settings=settings)
    try:
        directory = local_exports_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stem = "noi-dung-san-pham-" + clock.now_utc().astimezone().strftime("%Y%m%d-%H%M%S")
        suffix = 1
        with source.open("rb") as original:
            while True:
                name = stem + (f"-{suffix}" if suffix > 1 else "") + "." + result["format"]
                destination = directory / name
                try:
                    target = destination.open("xb")
                except FileExistsError:
                    suffix += 1
                    continue
                break
            try:
                with target:
                    shutil.copyfileobj(original, target)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
    except OSError:
        raise ApiError(500, "export_save_failed", "Không lưu được file. Kiểm tra quyền ghi thư mục ứng dụng rồi thử lại.") from None
    return destination.resolve()


class ExportRow(dict):
    """Delimiter is rendering context, never an extra public column."""
    tag_delimiter: str = ", "


def sanitize_cell(value: str) -> str:
    first = value.lstrip()
    # Tabs/newlines in a leading whitespace run also trigger spreadsheet import behavior.
    leading = value[:len(value) - len(first)]
    if first.startswith(("=", "+", "-", "@")) or any(c in leading for c in "\t\r\n"):
        return "'" + value
    return value


def select_export_rows(*, user: dict[str, Any], filters: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    owner = filters.get("owner_id") if user["role"] == "admin" else user["id"]
    if user["role"] != "admin" and filters.get("owner_id") is not None:
        raise ApiError(403, "forbidden", "Owner filter is restricted to administrators.")
    ids = filters.get("product_ids")
    with closing(connect(settings)) as conn:
        if ids is not None:
            for product_id in ids:
                item = conn.execute("SELECT owner_id FROM products WHERE id=?", (product_id,)).fetchone()
                if item is None or (user["role"] != "admin" and item["owner_id"] != user["id"]):
                    raise ApiError(404, "product_not_found", "Product not found.")
        query = """SELECT p.*, r.title, r.description, r.tags_json, r.warnings_json,
                   r.approval_state, r.stale, r.errors_json, r.profile_snapshot_json,
                   u.username, (SELECT original_name FROM product_images i WHERE i.product_id=p.id ORDER BY sort_order,id LIMIT 1) AS image_filename
                   FROM products p JOIN listing_revisions r ON r.id=p.current_revision_id JOIN users u ON u.id=p.owner_id WHERE 1=1"""
        params: list[Any] = []
        if owner is not None:
            query += " AND p.owner_id=?"
            params.append(owner)
        if ids is not None:
            if not ids:
                return []
            query += " AND p.id IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(ids)
        if not filters.get("include_drafts", False):
            query += " AND r.approval_state='approved' AND r.stale=0 AND r.errors_json='[]'"
        query += " ORDER BY p.updated_at DESC,p.id ASC"
        records = conn.execute(query, params).fetchall()
    rows: list[dict[str, Any]] = []
    for record in records:
        row = ExportRow(sku=record["sku"], image_filename=record["image_filename"] or "", title=record["title"],
                        description=record["description"], tags=json.loads(record["tags_json"]), marketplace=record["profile_id"],
                        language=record["language"], status="stale" if record["stale"] else record["approval_state"],
                        created_by=record["username"], updated_at=record["updated_at"], warnings=json.loads(record["warnings_json"]))
        row.tag_delimiter = json.loads(record["profile_snapshot_json"]).get("tag_delimiter", ", ")
        rows.append(row)
    return rows


def _text_values(row: dict[str, Any], delimiter: str) -> list[str]:
    values: list[str] = []
    for key in COLUMNS:
        value = row.get(key, "")
        if key == "tags" and isinstance(value, list):
            value = getattr(row, "tag_delimiter", delimiter).join(value)
        elif key == "warnings" and isinstance(value, list):
            value = "; ".join(value)
        values.append(sanitize_cell(str(value)))
    return values


def render_csv(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes:
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    writer.writerows(_text_values(row, tag_delimiter) for row in rows)
    return buffer.getvalue().encode("utf-8-sig")


def render_xlsx(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Listings"
    for row_index, values in enumerate([COLUMNS, *[_text_values(row, tag_delimiter) for row in rows]], 1):
        for col_index, value in enumerate(values, 1):
            cell = sheet.cell(row_index, col_index, value)
            cell.data_type = "s"
            cell.number_format = "@"
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def render_json(rows: list[dict[str, Any]]) -> bytes:
    return json.dumps([{key: row[key] for key in COLUMNS} for row in rows], ensure_ascii=False, indent=2).encode("utf-8")


def preview_export(*, user: dict[str, Any], filters: dict[str, Any], settings: Settings) -> dict[str, Any]:
    rows = select_export_rows(user=user, filters=filters, settings=settings)
    return {"columns": COLUMNS, "rows": rows[:5], "row_count": len(rows), "include_drafts": filters.get("include_drafts", False)}


def serialize_export(row: Any) -> dict[str, Any]:
    return {"id": row["id"], "user_id": row["user_id"], "format": row["format"], "filters": json.loads(row["filters_json"]),
            "row_count": row["row_count"], "filename": row["filename"], "created_at": row["created_at"],
            "download_url": f'/api/exports/{row["id"]}/download'}


def create_export(*, user: dict[str, Any], filters: dict[str, Any], format: ExportFormat,
                  settings: Settings, clock: Clock) -> dict[str, Any]:
    renderers = {"csv": render_csv, "xlsx": render_xlsx, "json": render_json}
    if format not in renderers:
        raise ApiError(422, "validation_failed", "Unsupported export format.")
    rows = select_export_rows(user=user, filters=filters, settings=settings)
    if not rows:
        raise ApiError(422, "empty_export", "No eligible current revisions to export.")
    data = renderers[format](rows)
    export_id = str(uuid4())
    filename = f"{export_id}.{format}"
    path = safe_data_path("exports/" + filename, settings=settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized_filters = {"product_ids": filters.get("product_ids"), "include_drafts": filters.get("include_drafts", False), "owner_id": filters.get("owner_id")}
    values = {"id": export_id, "user_id": user["id"], "format": format, "filters_json": json.dumps(normalized_filters),
              "row_count": len(rows), "filename": filename, "created_at": utcnow(clock)}
    try:
        path.write_bytes(data)
        with tx_immediate(settings=settings) as conn:
            conn.execute("INSERT INTO exports(id,user_id,format,filters_json,row_count,filename,created_at) VALUES(:id,:user_id,:format,:filters_json,:row_count,:filename,:created_at)", values)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return serialize_export(values)
