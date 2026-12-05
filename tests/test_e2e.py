"""Real service wiring with offline Gemini; no cross-module service patches."""
import csv
import json
from contextlib import closing
from io import BytesIO, StringIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.cli import main as cli
from app.db import connect, tx_immediate
from app.main import WorkerFileLock, create_app
from app.models import parse_utc
from app.services import images
from app.services.gemini import FakeGeminiClient
from app.services.queue import Worker
from app.services.rate_limiter import RateLimiter


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def upload(client, raw, count=1, **data):
    return ok(client.post("/api/products", data=data, files=[("files", (f"image-{i}.png", raw, "image/png")) for i in range(count)]), 201)["items"]


def enqueue(client, products, **kwargs):
    return ok(client.post("/api/jobs", json={"product_ids": [p["id"] for p in products], "idempotency_key": uuid4().hex, **kwargs}), 202)["items"]


def scalar(settings, sql, parameters=()):
    with closing(connect(settings)) as conn:
        return conn.execute(sql, parameters).fetchone()[0]


def current(client, product):
    return ok(client.get(f'/api/products/{product["id"]}'))


def approve(client, product):
    product = current(client, product)
    return ok(client.post(f'/api/products/{product["id"]}/approve', json={"revision_id": product["current_revision"]["id"], "acknowledged": True}))["product"]


def test_staff_workflow_exports_and_isolation(staff_client, second_staff_client, admin_client, settings, fake_clock, fake_gemini, tiny_png):
    response = ok(staff_client.post("/api/products", files=[
        ("files", ("front.png", tiny_png, "image/png")),
        ("files", ("bad.png", b"invalid image", "image/png")),
        ("files", ("back.png", tiny_png, "image/png")),
    ]), 201)
    products = response["items"]
    assert len(products) == 2 and len(response["errors"]) == 1
    product = ok(staff_client.post("/api/products/merge", json={"product_ids": [p["id"] for p in products], "expected_updated_at": {p["id"]: p["updated_at"] for p in products}}))
    assert len(product["images"]) == 2
    job = enqueue(staff_client, [product])[0]
    worker = Worker(settings=settings, gemini_client=fake_gemini, clock=fake_clock)
    assert worker.run_once()
    assert ok(staff_client.get(f'/api/jobs/{job["id"]}'))["state"] in {"succeeded", "needs_review"}
    product = current(staff_client, product)
    revision = product["current_revision"]
    assert revision and revision["title"] and revision["description"] and len(revision["tags"]) == 13
    assert revision["errors"] == [] and revision["approval_state"] != "approved"
    assert len(fake_gemini.calls) == scalar(settings, "SELECT count(*) FROM api_attempts") == 1
    assert len(fake_gemini.calls[0]["images"]) == 2

    title = "Mountain Nature Graphic Shirt, Mountain Design Shirt, Nature Inspired Art, Everyday Graphic Gift For Outdoor Enthusiasts"
    edited = ok(staff_client.post(f'/api/products/{product["id"]}/revisions', json={"base_revision_id": revision["id"], "title": title}), 201)
    assert edited["revision"]["stale"]
    assert staff_client.post(f'/api/products/{product["id"]}/approve', json={"revision_id": edited["revision"]["id"], "acknowledged": True}).status_code == 409
    refreshed = ok(staff_client.post(f'/api/products/{product["id"]}/refresh', json={"revision_id": edited["revision"]["id"], "idempotency_key": "refresh", "confirm_quota": True}), 202)
    assert "input_snapshot_json" not in json.dumps(refreshed) and "system_prompt" not in json.dumps(refreshed)
    fake_clock.advance(5)
    assert worker.run_once()
    product = current(staff_client, product)
    revision = product["current_revision"]
    assert revision["title"] == title and not revision["stale"] and revision["errors"] == []
    assert fake_gemini.calls[-1]["refresh"] and fake_gemini.calls[-1]["task_data"]["approved_title"] == title
    assert scalar(settings, "SELECT count(*) FROM api_attempts") == 2
    product = approve(staff_client, product)
    # SKU edits preserve approval, but must remain spreadsheet-safe on export.
    product = ok(staff_client.patch(f'/api/products/{product["id"]}', json={"expected_updated_at": product["updated_at"], "sku": '=HYPERLINK("malicious")'}))
    unapproved = upload(staff_client, tiny_png)[0]
    export_ids = []
    for format in ("csv", "xlsx", "json"):
        result = ok(staff_client.post("/api/exports", json={"format": format}), 201)
        assert result["row_count"] == 1
        export_ids.append(result["id"])
        download = staff_client.get(result["download_url"])
        assert download.status_code == 200
        if format == "csv":
            rows = list(csv.DictReader(StringIO(download.content.decode("utf-8-sig"))))
            assert len(rows) == 1 and rows[0]["sku"].startswith("'=")
        elif format == "xlsx":
            book = load_workbook(BytesIO(download.content))
            assert book.active.max_row == 2 and book.active["A2"].data_type == "s" and book.active["A2"].value.startswith("'=")
            book.close()
        else:
            rows = download.json()
            assert len(rows) == 1 and rows[0]["status"] == "approved" and rows[0]["sku"].startswith("=")
    assert ok(second_staff_client.get("/api/products"))["items"] == []
    assert ok(second_staff_client.get("/api/jobs"))["items"] == []
    assert ok(second_staff_client.get("/api/exports"))["items"] == []
    for path in (f'/api/products/{product["id"]}', product["images"][0]["full_url"], f'/api/jobs/{job["id"]}', f'/api/exports/{export_ids[0]}/download'):
        assert second_staff_client.get(path).status_code == 404
    assert ok(admin_client.get("/api/products"))["total"] == 2
    assert ok(admin_client.get("/api/admin/exports"))["total"] == 3
    staff_quota, admin_quota = ok(staff_client.get("/api/quota")), ok(admin_client.get("/api/admin/overview"))["quota"]
    assert staff_quota["used_today"] == admin_quota["used_today"] == 2
    assert staff_quota["user_used_today"] == 2 and admin_quota["user_used_today"] == 0
    assert staff_quota["remaining_today"] == settings.APP_RPD - 2
    actions = {row["action"] for row in ok(admin_client.get("/api/admin/audit"))["items"]}
    assert {"listing.edit", "listing.approve"} <= actions
    assert current(staff_client, unapproved)["current_revision"] is None


def test_snapshot_versions_real_prompt_admin_and_cache(staff_client, admin_client, settings, fake_clock, fake_gemini, tiny_png):
    original = upload(staff_client, tiny_png)[0]
    job = enqueue(staff_client, [original])[0]
    old_snapshot = json.loads(scalar(settings, "SELECT input_snapshot_json FROM jobs WHERE id=?", (job["id"],)))
    profile = ok(admin_client.get("/api/admin/presets"))["items"][0]
    prompt = ok(admin_client.post("/api/admin/prompts", json={"preset_id": profile["id"], "text": "New business version: {{language}}. Use only verified facts."}), 201)
    constraints = {**profile["constraints"], "system_prompt_version": prompt["version"], "tag_target_count": 10}
    new_profile = ok(admin_client.post("/api/admin/presets", json={"id": profile["id"], "name": profile["name"], "language": profile["language"], "constraints": constraints, "prompt_version_id": prompt["id"]}), 201)
    worker = Worker(settings=settings, gemini_client=fake_gemini, clock=fake_clock)
    assert worker.run_once()
    assert fake_gemini.calls[0]["system_prompt"] == old_snapshot["prompt"]["system_prompt"]
    assert fake_gemini.calls[0]["task_data"]["profile"]["tag_target_count"] == 13
    approved = approve(staff_client, original)
    # Same product retains its pinned profile version and can reuse its approval.
    cached = enqueue(staff_client, [approved])[0]
    assert cached["state"] == "succeeded" and cached["attempts"] == 0 and cached["result"]["source"] == "cache"
    assert current(staff_client, approved)["current_revision"]["approval_state"] == "draft"
    assert scalar(settings, "SELECT count(*) FROM api_attempts") == len(fake_gemini.calls) == 1
    # A newly uploaded product picks the active version and cannot reuse old output.
    new = upload(staff_client, tiny_png)[0]
    assert new["profile_version"] == new_profile["version"]
    new_job = enqueue(staff_client, [new])[0]
    assert new_job["state"] == "queued"
    fake_clock.advance(5)
    assert worker.run_once()
    assert fake_gemini.calls[-1]["task_data"]["profile"]["tag_target_count"] == 10
    assert len(current(staff_client, new)["current_revision"]["tags"]) == 10
    preview = ok(admin_client.post("/api/admin/prompts/preview", json={"profile_id": profile["id"], "profile_version": new_profile["version"], "text": "Return 99 tags."}))
    assert preview["errors"]


def test_purged_images_fail_before_cache_and_evidence_refresh(staff_client, settings, fake_clock, fake_gemini, tiny_png):
    product = upload(staff_client, tiny_png)[0]
    enqueue(staff_client, [product])
    worker = Worker(settings=settings, gemini_client=fake_gemini, clock=fake_clock)
    assert worker.run_once()
    product = approve(staff_client, product)
    fake_clock.advance(31 * 86400)
    # Re-login because sessions last 12h; upload fixture's login is a real route.
    login = ok(staff_client.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"}))
    staff_client.headers["X-CSRF-Token"] = login["csrf_token"]
    images.cleanup_retention(settings=settings, clock=fake_clock, retention_days=30, active_product_ids=[])
    for mode in ("generate_all", "refresh_from_title"):
        response = staff_client.post("/api/jobs", json={"product_ids": [product["id"]], "idempotency_key": uuid4().hex, "mode": mode, "confirm_quota": True})
        assert response.status_code == 422 and response.json()["error"]["code"] == "images_required"
    assert scalar(settings, "SELECT count(*) FROM jobs") == 1
    assert len(fake_gemini.calls) == 1


def test_100_uploaded_products_respect_rolling_rpm(staff_client, settings, fake_clock, fake_gemini, tiny_png):
    products = []
    for _ in range(5):
        products.extend(upload(staff_client, tiny_png, 20))
    assert len(enqueue(staff_client, products)) == 100
    worker = Worker(settings=settings, gemini_client=fake_gemini, clock=fake_clock)
    for _ in range(1200):
        before = len(fake_gemini.calls)
        worker.run_once()
        assert len(fake_gemini.calls) <= before + 1
        if len(fake_gemini.calls) == 100:
            break
        fake_clock.advance(1)
    assert len(fake_gemini.calls) == scalar(settings, "SELECT count(*) FROM api_attempts") == 100
    with closing(connect(settings)) as conn:
        times = [parse_utc(row[0]).timestamp() for row in conn.execute("SELECT started_at FROM api_attempts ORDER BY started_at")]
        assert conn.execute("SELECT count(*) FROM jobs WHERE state IN ('succeeded','needs_review')").fetchone()[0] == 100
    assert all(b - a >= 5 for a, b in zip(times, times[1:]))
    assert all(sum(t - 60 < other <= t for other in times) <= settings.APP_RPM for t in times)


def test_restart_interrupts_running_and_preserves_quota(staff_client, settings, fake_clock, fake_gemini, tiny_png):
    product = upload(staff_client, tiny_png)[0]
    job = enqueue(staff_client, [product])[0]
    actor = ok(staff_client.get("/api/auth/me"))["user"]
    reservation = RateLimiter(settings=settings, clock=fake_clock).reserve(job_id=job["id"], user_id=actor["id"], mode="generate_all")
    assert reservation.granted
    replacement = create_app(settings=settings, gemini_client=FakeGeminiClient(), clock=fake_clock, start_worker=False)
    with TestClient(replacement):
        worker = Worker(settings=settings, gemini_client=replacement.state.gemini_client, clock=fake_clock)
        assert not worker.run_once()
        assert scalar(settings, "SELECT state FROM jobs WHERE id=?", (job["id"],)) == "interrupted"
        assert scalar(settings, "SELECT result_code FROM api_attempts WHERE id=?", (reservation.attempt_id,)) == "interrupted"
        assert worker.limiter.snapshot()["used_today"] == 1
        assert replacement.state.gemini_client.calls == []


def test_admin_test_api_limiter_settings_and_real_worker_rotation(admin_client, settings, app, fake_clock, fake_gemini, tmp_path):
    worker = Worker(settings=settings, pool=app.state.key_pool, clock=fake_clock)
    app.state.worker = worker
    app.state.env_path = tmp_path / ".env"
    result = ok(admin_client.post("/api/admin/test-api", json={"idempotency_key": "before-rotation", "confirm_quota": True}), 202)
    assert result["job"]["product_id"] is None and worker.run_once()
    assert len(fake_gemini.calls) == 1 and len(fake_gemini.calls[0]["images"]) == 1
    assert ok(admin_client.get(f'/api/jobs/{result["job"]["id"]}'))["state"] == "succeeded"
    ok(admin_client.post("/api/admin/queue/pause", json={}))
    ok(admin_client.put("/api/admin/apikey", json={"keys": ["offline-test-key-only"]}))
    new_client = worker.pool.client(worker.pool.ids()[0])
    assert new_client is not fake_gemini
    ok(admin_client.patch("/api/admin/settings", json={"app_rpm": 2, "app_rpd": 10}))
    ok(admin_client.post("/api/admin/test-api", json={"idempotency_key": "after-rotation", "confirm_quota": True}), 202)
    fake_clock.advance(5)
    assert not worker.run_once()  # paused still applies to the real limiter
    ok(admin_client.post("/api/admin/queue/resume", json={}))
    assert worker.run_once() and len(new_client.calls) == 1
    quota = ok(admin_client.get("/api/admin/overview"))["quota"]
    assert quota["used_today"] == 1 and quota["remaining_today"] == 9 and quota["app_rpm"] == 2
    ok(admin_client.post("/api/admin/test-api", json={"idempotency_key": "rpm-denied", "confirm_quota": True}), 202)
    fake_clock.advance(5)
    assert worker.run_once()
    ok(admin_client.post("/api/admin/test-api", json={"idempotency_key": "rpm-full", "confirm_quota": True}), 202)
    fake_clock.advance(5)
    assert not worker.run_once()
    assert scalar(settings, "SELECT count(*) FROM api_attempts") == 3
    assert "offline-test-key-only" not in admin_client.get("/api/admin/audit").text


def test_cli_backup_restore_database_and_images(staff_client, settings, fake_clock, fake_gemini, tiny_png, tmp_path):
    product = upload(staff_client, tiny_png)[0]
    enqueue(staff_client, [product])
    assert Worker(settings=settings, gemini_client=fake_gemini, clock=fake_clock).run_once()
    product = approve(staff_client, product)
    export = ok(staff_client.post("/api/exports", json={"format": "json"}), 201)
    expected = {p.relative_to(settings.DATA_DIR).as_posix(): p.read_bytes() for name in ("images", "exports") for p in (settings.DATA_DIR / name).rglob("*") if p.is_file()}
    bundle = tmp_path / "backup"
    assert cli(["backup", "--dest", str(bundle)]) == 0
    lock = WorkerFileLock(settings.DATA_DIR / "worker.lock")
    assert lock.acquire()
    try:
        assert cli(["backup", "--dest", str(tmp_path / "busy")]) == 1
        assert cli(["restore", "--src", str(bundle)]) == 1
    finally:
        lock.release()
    assert staff_client.delete(f'/api/products/{product["id"]}').status_code == 200
    assert scalar(settings, "SELECT count(*) FROM products") == 0
    assert cli(["restore", "--src", str(bundle)]) == 0
    assert scalar(settings, "SELECT count(*) FROM products") == 1
    assert scalar(settings, "SELECT count(*) FROM api_attempts") == 1
    assert current(staff_client, product)["current_revision"]["approval_state"] == "approved"
    for name, content in expected.items():
        assert (settings.DATA_DIR / name).read_bytes() == content
    assert staff_client.get(export["download_url"]).status_code == 200
    (bundle / "images" / next((bundle / "images").iterdir()).name / "unexpected").write_bytes(b"damaged")
    assert cli(["restore", "--src", str(bundle)]) == 1
    assert scalar(settings, "SELECT count(*) FROM products") == 1


def test_upload_cap_and_server_file_count(staff_client, settings, tiny_png):
    assert settings.MAX_FILES_PER_UPLOAD == 100
    assert settings.upload_request_files == 20
    page = staff_client.get("/")
    assert 'data-max-files-per-upload="100"' in page.text
    assert 'data-upload-request-files="20"' in page.text
    assert settings.upload_max_bytes == settings.IMAGE_MAX_BYTES * 20 + 1024 * 1024
    response = staff_client.post("/api/products", content=b"small", headers={"Content-Length": str(settings.upload_max_bytes + 1)})
    assert response.status_code == 413
    response = staff_client.post("/api/products", files=[("files", (f"{i}.png", tiny_png, "image/png")) for i in range(21)])
    assert response.status_code == 422
    assert scalar(settings, "SELECT count(*) FROM products") == 0


def test_unexpected_error_is_contained_without_secret_or_traceback(app, caplog):
    @app.get("/integration-error")
    def fail():
        raise RuntimeError("sensitive-key-or-prompt-must-not-leak")

    with TestClient(app) as client:
        response = client.get("/integration-error")
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "internal_error"
        assert "sensitive-key-or-prompt-must-not-leak" not in response.text + caplog.text
        assert all(record.exc_info is None for record in caplog.records)
