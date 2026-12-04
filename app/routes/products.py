"""Authenticated product, image, and revision endpoints."""
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import Field, model_validator

from app.auth import ApiError, require_user
from app.db import connect, tx_immediate
from app.models import ACTIVE_JOB_STATES, ApprovalState, JobState, parse_utc, utcnow
from app.schemas import Evidence, Metadata, ProfileConstraints, StrictModel
from app.services import images, queue
from app.services.validation import validate_metadata

router = APIRouter()


class ProductPatch(StrictModel):
    expected_updated_at: str
    sku: str | None = None
    display_name: str | None = None
    verified_facts: dict[str, Any] | None = None
    profile_id: str | None = None
    language: str | None = None
    product_type: str | None = None

    @model_validator(mode="after")
    def nonnull(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Explicit null is not allowed")
        return self


class MergeRequest(StrictModel):
    product_ids: list[str] = Field(min_length=2)
    expected_updated_at: dict[str, str]


class RevisionRequest(StrictModel):
    base_revision_id: str | None
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    confirm_consistent: bool = False

    @model_validator(mode="after")
    def fields_valid(self):
        fields = self.model_fields_set & {"title", "description", "tags"}
        if not fields or any(getattr(self, key) is None for key in fields):
            raise ValueError("Supply at least one non-null metadata field")
        return self


class ApprovalRequest(StrictModel):
    revision_id: str
    acknowledged: bool = False


class RejectRequest(StrictModel):
    revision_id: str
    reason: str | None = Field(default=None, max_length=500)


class RefreshRequest(StrictModel):
    revision_id: str
    idempotency_key: str = Field(min_length=1, max_length=256)
    confirm_quota: bool = False


def owned_product(conn: sqlite3.Connection, product_id: str, user: dict[str, Any]) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if row is None or (user["role"] != "admin" and row["owner_id"] != user["id"]):
        raise ApiError(404, "product_not_found", "Product not found.")
    return row


def _profile(conn: sqlite3.Connection, profile_id: str, version: int | None = None) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM marketplace_profiles WHERE id=? AND " + ("active=1" if version is None else "version=?"),
                       (profile_id,) if version is None else (profile_id, version)).fetchone()
    if row is None:
        raise ApiError(422, "validation_failed", "Marketplace profile not found.")
    return row


def serialize_revision(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"id": row["id"], "product_id": row["product_id"], "revision_no": row["revision_no"],
            "title": row["title"], "description": row["description"], "tags": json.loads(row["tags_json"]),
            "visual_evidence": json.loads(row["evidence_json"]) or None, "warnings": json.loads(row["warnings_json"]),
            "errors": json.loads(row["errors_json"]), "needs_review": bool(row["needs_review"]), "stale": bool(row["stale"]),
            "approval_state": row["approval_state"], "source": row["source"], "prompt_version_id": row["prompt_version_id"],
            "profile_snapshot": json.loads(row["profile_snapshot_json"]), "created_at": row["created_at"]}


def _job(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    keys = ("id", "user_id", "product_id", "base_revision_id", "mode", "state", "attempts", "retry_at", "lease_until", "error_code", "error_message", "created_at", "updated_at", "started_at", "finished_at")
    result = {k: row[k] for k in keys}
    result["discard_result"] = bool(row["discard_result"])
    raw = json.loads(row["result_json"]) if row["result_json"] else None
    result["result"] = {"revision_id": raw.get("revision_id"), "source": raw.get("source", "gemini"), "superseded": bool(raw.get("superseded", False))} if raw else None
    return result


def serialize_product(conn: sqlite3.Connection, row: Any) -> dict[str, Any]:
    result = {k: row[k] for k in ("id", "owner_id", "sku", "display_name", "profile_id", "profile_version", "language", "product_type", "current_revision_id", "created_at", "updated_at")}
    result["verified_facts"] = json.loads(row["facts_json"])
    revision = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (row["current_revision_id"],)).fetchone()
    result["current_revision"] = serialize_revision(revision)
    result["images"] = []
    for image in conn.execute("SELECT * FROM product_images WHERE product_id=? ORDER BY sort_order,id", (row["id"],)):
        item = {k: image[k] for k in ("id", "original_name", "sort_order", "mime", "width", "height", "bytes")}
        prefix = f'/api/products/{row["id"]}/images/{image["id"]}'
        item.update(thumb_url=prefix + "/thumb", full_url=prefix + "/full")
        result["images"].append(item)
    result["latest_job"] = _job(conn.execute("SELECT * FROM jobs WHERE product_id=? ORDER BY created_at DESC,id LIMIT 1", (row["id"],)).fetchone())
    return result


def _active(conn: sqlite3.Connection, product_id: str) -> bool:
    return conn.execute("SELECT 1 FROM jobs WHERE product_id=? AND state IN (?,?,?,?)", (product_id, *ACTIVE_JOB_STATES)).fetchone() is not None


def _timestamp(request: Request, previous: str | None = None) -> str:
    now = utcnow(request.app.state.clock)
    if previous and now <= previous:
        return (parse_utc(previous) + timedelta(microseconds=1)).isoformat(timespec="microseconds")
    return now


def _audit(conn: sqlite3.Connection, request: Request, user: dict[str, Any], action: str, entity_id: str, details: dict[str, Any] | None = None) -> None:
    conn.execute("INSERT INTO audit_logs(id,actor_id,action,entity_id,sanitized_details_json,created_at) VALUES(?,?,?,?,?,?)",
                 (str(uuid4()), user["id"], action, entity_id, json.dumps(details or {}), utcnow(request.app.state.clock)))


def _new_revision(conn: sqlite3.Connection, product: Any, request: Request, *, title: str, description: str,
                  tags: list[str], stale: bool, previous: Any = None) -> sqlite3.Row:
    profile_row = _profile(conn, product["profile_id"], product["profile_version"])
    profile = ProfileConstraints.model_validate_json(profile_row["constraints_json"])
    effective = profile.model_copy(update={"language": product["language"]})
    evidence = json.loads(previous["evidence_json"]) if previous else {}
    metadata = Metadata(title=title, description=description, tags=tags,
                        visual_evidence=Evidence.model_validate(evidence) if evidence else Evidence(product_type=product["product_type"], visible_text="", design_summary=""),
                        needs_review=bool(previous["needs_review"]) if previous else False,
                        warnings=json.loads(previous["warnings_json"]) if previous else [])
    validated = validate_metadata(metadata, effective, product_type=product["product_type"])
    revision_id = str(uuid4())
    number = conn.execute("SELECT COALESCE(MAX(revision_no),0)+1 FROM listing_revisions WHERE product_id=?", (product["id"],)).fetchone()[0]
    conn.execute("""INSERT INTO listing_revisions(id,product_id,revision_no,title,description,tags_json,evidence_json,warnings_json,errors_json,needs_review,stale,approval_state,source,prompt_version_id,profile_snapshot_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,'draft','manual',?,?,?)""",
                 (revision_id, product["id"], number, validated.metadata.title, validated.metadata.description,
                  json.dumps(validated.metadata.tags, ensure_ascii=False), json.dumps(evidence), json.dumps(validated.warnings), json.dumps(validated.errors),
                  int(metadata.needs_review), int(stale), profile_row["prompt_version_id"], profile.model_dump_json(), utcnow(request.app.state.clock)))
    conn.execute("UPDATE products SET current_revision_id=?,updated_at=? WHERE id=?", (revision_id, _timestamp(request, product["updated_at"]), product["id"]))
    return conn.execute("SELECT * FROM listing_revisions WHERE id=?", (revision_id,)).fetchone()


def _stale_copy(conn: sqlite3.Connection, product: Any, request: Request) -> None:
    if product["current_revision_id"]:
        old = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (product["current_revision_id"],)).fetchone()
        _new_revision(conn, product, request, title=old["title"], description=old["description"], tags=json.loads(old["tags_json"]), stale=True, previous=old)


@router.get("/api/profiles")
def list_profiles(request: Request, user: dict = Depends(require_user)):
    with closing(connect(request.app.state.settings)) as conn:
        rows = conn.execute("SELECT * FROM marketplace_profiles WHERE active=1 ORDER BY name,id").fetchall()
    return {"items": [{"id": r["id"], "version": r["version"], "name": r["name"], "language": r["language"], "constraints": json.loads(r["constraints_json"]), "prompt_version_id": r["prompt_version_id"], "active": bool(r["active"])} for r in rows]}


def _stage_upload(raw: bytes, filename: str, *, settings) -> tuple[str, images.ProcessedImage]:
    """CPU and filesystem work runs in a worker thread without a DB transaction."""
    image = images.process_image(raw, filename, settings=settings)
    try:
        images.validate_inline_images([(images.safe_data_path(image.processed_path, settings=settings).read_bytes(), image.mime)])
        product_id = str(uuid4())
        image = images.attach_image(image, product_id, settings=settings)
        return product_id, image
    except BaseException:
        images.remove_image_files(image, settings=settings)
        raise


def _discard_uploads(staged: list[tuple[str, images.ProcessedImage, str]], *, settings) -> None:
    for _, image, _ in staged:
        images.remove_image_files(image, settings=settings)


def _save_uploads(staged: list[tuple[str, images.ProcessedImage, str]], *, settings, clock,
                  user: dict[str, Any], facts: dict[str, Any], profile_id: str,
                  language: str, product_type: str) -> list[dict[str, Any]]:
    facts_json = json.dumps(facts, ensure_ascii=False, allow_nan=False)
    now = utcnow(clock)
    with closing(connect(settings)) as conn:
        # Only SQL inserts are protected by this write lock; no image work or awaits.
        with tx_immediate(conn):
            profile = _profile(conn, profile_id)
            for product_id, image, sku in staged:
                conn.execute("""INSERT INTO products(id,owner_id,sku,display_name,facts_json,profile_id,profile_version,language,product_type,created_at,updated_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                             (product_id, user["id"], sku, image.original_name, facts_json, profile_id,
                              profile["version"], language, product_type, now, now))
                fields = asdict(image)
                fields.update(product_id=product_id, sort_order=0)
                keys = list(fields)
                conn.execute("INSERT INTO product_images(" + ",".join(keys) + ") VALUES(" + ",".join("?" for _ in keys) + ")", tuple(fields.values()))
            return [serialize_product(conn, owned_product(conn, product_id, user)) for product_id, _, _ in staged]


@router.post("/api/products", status_code=201)
async def upload_products(request: Request, files: list[UploadFile] = File(...), profile_id: str = Form("general-en"),
                          language: str | None = Form(None), product_type: str = Form("Auto"),
                          verified_facts: str = Form("{}"), sku_map: str = Form("{}"), user: dict = Depends(require_user)):
    settings = request.app.state.settings
    if not 1 <= len(files) <= settings.upload_request_files:
        raise ApiError(422, "image_limit", "Upload file count exceeds the allowed limit.")
    try:
        facts = json.loads(verified_facts)
        mapping = json.loads(sku_map)
        if not isinstance(facts, dict) or not isinstance(mapping, dict) or any(not isinstance(v, str) for v in mapping.values()):
            raise ValueError
        json.dumps(facts, allow_nan=False)
    except (ValueError, TypeError):
        raise ApiError(422, "validation_failed", "Facts and SKU mapping must be JSON objects; SKUs must be strings.") from None
    staged: list[tuple[str, images.ProcessedImage, str]] = []
    errors: list[dict[str, Any]] = []
    try:
        for index, upload in enumerate(files):
            filename = upload.filename or "image"
            try:
                raw = await upload.read(settings.IMAGE_MAX_BYTES + 1)
                product_id, image = await run_in_threadpool(_stage_upload, raw, filename, settings=settings)
                staged.append((product_id, image, mapping.get(filename, mapping.get(image.original_name, ""))))
            except ApiError as exc:
                if exc.detail["code"] not in ("invalid_image", "image_limit"):
                    raise
                basename = filename.replace("\\", "/").rsplit("/", 1)[-1] or "image"
                errors.append({"index": index, "filename": basename, "code": exc.detail["code"], "message": exc.detail["message"]})
        if not staged:
            return JSONResponse(status_code=422, content={"error": {"code": "invalid_image", "message": "No valid images were uploaded.", "errors": errors}})
        items = await run_in_threadpool(_save_uploads, staged, settings=settings, clock=request.app.state.clock,
                                        user=user, facts=facts, profile_id=profile_id,
                                        language=language or settings.DEFAULT_LANGUAGE, product_type=product_type)
        return {"items": items, "errors": errors}
    except BaseException:
        await run_in_threadpool(_discard_uploads, staged, settings=settings)
        raise
    finally:
        for upload in files:
            await upload.close()


@router.get("/api/products")
def list_products(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                  q: str | None = None, approval_state: ApprovalState | None = None, job_state: JobState | None = None,
                  owner_id: str | None = None, user: dict = Depends(require_user)):
    if user["role"] != "admin" and owner_id is not None:
        raise ApiError(403, "forbidden", "Owner filter is restricted to administrators.")
    clauses: list[str] = []
    params: list[Any] = []
    if user["role"] != "admin" or owner_id:
        clauses.append("p.owner_id=?")
        params.append(owner_id or user["id"])
    if q:
        clauses.append("(p.sku LIKE ? ESCAPE '\\' OR p.display_name LIKE ? ESCAPE '\\' OR r.title LIKE ? ESCAPE '\\')")
        search = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params.extend([search] * 3)
    if approval_state:
        clauses.append("r.approval_state=?")
        params.append(approval_state)
    if job_state:
        clauses.append("(SELECT state FROM jobs j WHERE j.product_id=p.id ORDER BY j.created_at DESC,j.id LIMIT 1)=?")
        params.append(job_state)
    query = " FROM products p LEFT JOIN listing_revisions r ON r.id=p.current_revision_id" + (" WHERE " + " AND ".join(clauses) if clauses else "")
    with closing(connect(request.app.state.settings)) as conn:
        total = conn.execute("SELECT COUNT(*)" + query, params).fetchone()[0]
        rows = conn.execute("SELECT p.*" + query + " ORDER BY p.updated_at DESC,p.id ASC LIMIT ? OFFSET ?", (*params, page_size, (page - 1) * page_size)).fetchall()
        return {"items": [serialize_product(conn, row) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.post("/api/products/merge")
def merge_products(body: MergeRequest, request: Request, user: dict = Depends(require_user)):
    settings = request.app.state.settings
    if len(set(body.product_ids)) != len(body.product_ids) or len(body.product_ids) > settings.MAX_IMAGES_PER_PRODUCT:
        raise ApiError(422, "image_limit", "Select distinct products within the image limit.")
    with tx_immediate(settings=settings) as conn:
        products = [owned_product(conn, product_id, user) for product_id in body.product_ids]
        first = products[0]
        all_images = []
        for index, product in enumerate(products):
            if product["updated_at"] != body.expected_updated_at.get(product["id"]):
                raise ApiError(409, "version_conflict", "A selected product changed.")
            if product["owner_id"] != first["owner_id"] or any(product[k] != first[k] for k in ("profile_id", "profile_version", "language")) or _active(conn, product["id"]):
                raise ApiError(409, "merge_conflict", "Products must share owner, profile and language and have no active jobs.")
            if index and (product["current_revision_id"] or conn.execute("SELECT 1 FROM listing_revisions WHERE product_id=?", (product["id"],)).fetchone() or conn.execute("SELECT 1 FROM jobs WHERE product_id=?", (product["id"],)).fetchone()):
                raise ApiError(409, "merge_conflict", "Source products with history cannot be merged.")
            all_images.extend(conn.execute("SELECT * FROM product_images WHERE product_id=? ORDER BY sort_order,id", (product["id"],)).fetchall())
        if len(all_images) > settings.MAX_IMAGES_PER_PRODUCT:
            raise ApiError(422, "image_limit", "Merged product would exceed the image limit.")
        images.ensure_images_available(all_images, settings=settings)
        images.validate_inline_images([(images.safe_data_path(image["processed_path"], settings=settings).read_bytes(), image["mime"]) for image in all_images])
        for index, image in enumerate(all_images):
            conn.execute("UPDATE product_images SET product_id=?,sort_order=? WHERE id=?", (first["id"], index, image["id"]))
        for product in products[1:]:
            conn.execute("DELETE FROM products WHERE id=?", (product["id"],))
        _stale_copy(conn, first, request)
        conn.execute("UPDATE products SET updated_at=? WHERE id=?", (_timestamp(request, first["updated_at"]), first["id"]))
        return serialize_product(conn, owned_product(conn, first["id"], user))


@router.get("/api/products/{product_id}")
def get_product(product_id: str, request: Request, user: dict = Depends(require_user)):
    with closing(connect(request.app.state.settings)) as conn:
        return serialize_product(conn, owned_product(conn, product_id, user))


@router.patch("/api/products/{product_id}")
def patch_product(product_id: str, body: ProductPatch, request: Request, user: dict = Depends(require_user)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        product = owned_product(conn, product_id, user)
        if product["updated_at"] != body.expected_updated_at:
            raise ApiError(409, "version_conflict", "Product changed; reload before editing.")
        values = body.model_dump(exclude_unset=True, exclude={"expected_updated_at"})
        changed = {k: v for k, v in values.items() if v != (json.loads(product["facts_json"]) if k == "verified_facts" else product[k])}
        invalidate = bool(changed.keys() & {"verified_facts", "profile_id", "language", "product_type"})
        if invalidate and product["current_revision_id"] is None and _active(conn, product_id):
            raise ApiError(409, "version_conflict", "Wait for the active job before changing product inputs.")
        if "profile_id" in changed:
            changed["profile_version"] = _profile(conn, changed["profile_id"])["version"]
        if "verified_facts" in changed:
            changed["facts_json"] = json.dumps(changed.pop("verified_facts"), ensure_ascii=False, allow_nan=False)
        if changed:
            changed["updated_at"] = _timestamp(request, product["updated_at"])
            conn.execute("UPDATE products SET " + ",".join(key + "=?" for key in changed) + " WHERE id=?", (*changed.values(), product_id))
            if invalidate:
                _stale_copy(conn, owned_product(conn, product_id, user), request)
        return serialize_product(conn, owned_product(conn, product_id, user))


@router.post("/api/products/{product_id}/revisions", status_code=201)
def manual_revision(product_id: str, body: RevisionRequest, request: Request, user: dict = Depends(require_user)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        product = owned_product(conn, product_id, user)
        if product["current_revision_id"] != body.base_revision_id:
            raise ApiError(409, "stale_revision", "Current revision changed.")
        if product["current_revision_id"] is None and _active(conn, product_id):
            raise ApiError(409, "version_conflict", "Wait for the active job before changing product inputs.")
        old = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (body.base_revision_id,)).fetchone()
        title = body.title if body.title is not None else old["title"] if old else ""
        description = body.description if body.description is not None else old["description"] if old else ""
        tags = body.tags if body.tags is not None else json.loads(old["tags_json"]) if old else []
        consistent = body.description is not None and body.tags is not None and body.confirm_consistent
        title_changed = title != (old["title"] if old else "")
        stale = (title_changed or bool(old and old["stale"])) and not consistent
        revision = _new_revision(conn, product, request, title=title, description=description, tags=tags, stale=stale, previous=old)
        _audit(conn, request, user, "listing.edit", revision["id"])
        return {"product": serialize_product(conn, owned_product(conn, product_id, user)), "revision": serialize_revision(revision)}


@router.post("/api/products/{product_id}/approve")
def approve_product(product_id: str, body: ApprovalRequest, request: Request, user: dict = Depends(require_user)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        product = owned_product(conn, product_id, user)
        if product["current_revision_id"] != body.revision_id:
            raise ApiError(409, "stale_revision", "Only the current revision can be approved.")
        revision = conn.execute("SELECT * FROM listing_revisions WHERE id=?", (body.revision_id,)).fetchone()
        if revision is None or revision["stale"]:
            raise ApiError(409, "stale_revision", "Refresh stale metadata before approval.")
        constraints = ProfileConstraints.model_validate_json(revision["profile_snapshot_json"])
        check = validate_metadata(Metadata(title=revision["title"], description=revision["description"], tags=json.loads(revision["tags_json"]),
                                          visual_evidence=Evidence(product_type="", visible_text="", design_summary=""), needs_review=bool(revision["needs_review"]), warnings=json.loads(revision["warnings_json"])), constraints, product_type=product["product_type"])
        if json.loads(revision["errors_json"]) or check.errors or not revision["description"].strip() or not json.loads(revision["tags_json"]):
            raise ApiError(422, "validation_failed", "Correct listing errors before approval.")
        if (check.warnings or revision["needs_review"]) and not body.acknowledged:
            raise ApiError(422, "warnings_unacknowledged", "Acknowledge review warnings before approval.")
        conn.execute("UPDATE listing_revisions SET approval_state='approved' WHERE id=?", (body.revision_id,))
        conn.execute("UPDATE products SET updated_at=? WHERE id=?", (_timestamp(request, product["updated_at"]), product_id))
        _audit(conn, request, user, "listing.approve", body.revision_id)
        product_json = serialize_product(conn, owned_product(conn, product_id, user))
        return {"product": product_json, "revision": product_json["current_revision"]}


@router.post("/api/products/{product_id}/reject")
def reject_product(product_id: str, body: RejectRequest, request: Request, user: dict = Depends(require_user)):
    with tx_immediate(settings=request.app.state.settings) as conn:
        product = owned_product(conn, product_id, user)
        if not body.revision_id or product["current_revision_id"] != body.revision_id:
            raise ApiError(409, "revision_not_current", "Only the current revision can be rejected.")
        conn.execute("UPDATE listing_revisions SET approval_state='rejected' WHERE id=?", (body.revision_id,))
        conn.execute("UPDATE products SET updated_at=? WHERE id=?", (_timestamp(request, product["updated_at"]), product_id))
        _audit(conn, request, user, "listing.reject", body.revision_id, {"reason": body.reason})
        product_json = serialize_product(conn, owned_product(conn, product_id, user))
        return {"product": product_json, "revision": product_json["current_revision"]}


@router.post("/api/products/{product_id}/refresh", status_code=202)
def refresh_product(product_id: str, body: RefreshRequest, request: Request, user: dict = Depends(require_user)):
    with closing(connect(request.app.state.settings)) as conn:
        product = owned_product(conn, product_id, user)
        revision = conn.execute("SELECT title FROM listing_revisions WHERE id=?", (product["current_revision_id"],)).fetchone()
        if product["current_revision_id"] != body.revision_id or revision is None or not revision["title"].strip():
            raise ApiError(409, "stale_revision", "Refresh requires the exact current title.")
        images.ensure_images_available(conn.execute("SELECT * FROM product_images WHERE product_id=?", (product_id,)).fetchall(), settings=request.app.state.settings)
    if not body.confirm_quota:
        raise ApiError(422, "validation_failed", "Confirm quota use before refresh.")
    jobs = queue.enqueue_jobs(product_ids=[product_id], user=user, mode="refresh_from_title", idempotency_key=body.idempotency_key, settings=request.app.state.settings, clock=request.app.state.clock)
    return {"items": [queue.serialize_job(job) for job in jobs], "accepted": len(jobs)}


@router.delete("/api/products/{product_id}")
def delete_product(product_id: str, request: Request, user: dict = Depends(require_user)):
    settings = request.app.state.settings
    with tx_immediate(settings=settings) as conn:
        owned_product(conn, product_id, user)
        if _active(conn, product_id):
            raise ApiError(409, "version_conflict", "Products with active jobs cannot be deleted.")
        files = [dict(row) for row in conn.execute("SELECT * FROM product_images WHERE product_id=?", (product_id,))]
        # Keep immutable quota reservations while removing product-bound history.
        conn.execute("UPDATE api_attempts SET job_id=NULL WHERE job_id IN (SELECT id FROM jobs WHERE product_id=?)", (product_id,))
        conn.execute("DELETE FROM jobs WHERE product_id=?", (product_id,))
        conn.execute("UPDATE products SET current_revision_id=NULL WHERE id=?", (product_id,))
        conn.execute("DELETE FROM products WHERE id=?", (product_id,))
        _audit(conn, request, user, "product.delete", product_id)
    for image in files:
        images.remove_image_files(image, settings=settings)
    return {"ok": True}


@router.get("/api/products/{product_id}/images/{image_id}/{kind}")
def get_image(product_id: str, image_id: str, kind: str, request: Request, user: dict = Depends(require_user)):
    if kind not in ("thumb", "full"):
        raise ApiError(404, "image_not_found", "Image not found.")
    settings = request.app.state.settings
    image = images.get_owned_image(product_id, image_id, user=user, settings=settings)
    if kind == "full" and image["purged_at"] is not None:
        raise ApiError(410, "image_purged", "Full image was removed by the retention policy.")
    path = images.safe_data_path(image["thumb_path" if kind == "thumb" else "processed_path"], settings=settings)
    if not path.is_file():
        raise ApiError(404, "image_not_found", "Image not found.")
    return FileResponse(path, media_type="image/jpeg" if kind == "thumb" else image["mime"], headers={"Cache-Control": "private", "X-Content-Type-Options": "nosniff"})
