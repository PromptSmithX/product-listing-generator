import json
from uuid import uuid4

import pytest


def upload(client, raw, filename="design.png"):
    response = client.post("/api/products", files=[("files", (filename, raw, "image/png"))])
    assert response.status_code == 201, response.text
    return response.json()["items"][0]


def save(client, product, **updates):
    body = {"base_revision_id": product["current_revision_id"], "title": "Mountain design shirt",
            "description": "A mountain design shirt for outdoor adventures. " * 4,
            "tags": [f"mountain {i}" for i in range(13)], "confirm_consistent": True}
    body.update(updates)
    response = client.post(f'/api/products/{product["id"]}/revisions', json=body)
    assert response.status_code == 201, response.text
    return response.json()["product"]


def test_upload_shape_list_image_and_profiles(staff_client, tiny_png, settings):
    product = upload(staff_client, tiny_png, "0001.png")
    assert set(product) == {"id", "owner_id", "sku", "display_name", "verified_facts", "profile_id", "profile_version", "language", "product_type", "current_revision_id", "current_revision", "images", "latest_job", "created_at", "updated_at"}
    assert product["current_revision"] is None and product["latest_job"] is None
    image = product["images"][0]
    assert set(image) == {"id", "original_name", "sort_order", "mime", "width", "height", "bytes", "thumb_url", "full_url"}
    for key in ("thumb_url", "full_url"):
        response = staff_client.get(image[key])
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "private"
        assert response.headers["content-type"].startswith("image/")
    listing = staff_client.get("/api/products", params={"q": "0001", "page_size": 1}).json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == product["id"]
    assert staff_client.get("/api/products", params={"q": "%"}).json()["total"] == 0
    profile = staff_client.get("/api/profiles").json()["items"][0]
    assert profile["constraints"]["title_max_chars"] == 140
    assert "text" not in profile
    assert list((settings.DATA_DIR / "images" / product["id"]).iterdir())


def test_partial_upload_errors_order_and_limit(staff_client, tiny_png, settings):
    response = staff_client.post("/api/products", files=[("files", ("first.png", tiny_png)), ("files", ("../../bad.jpg", b"bad")), ("files", ("last.png", tiny_png))])
    assert response.status_code == 201, response.text
    result = response.json()
    assert set(result) == {"items", "errors"}
    assert [p["display_name"] for p in result["items"]] == ["first.png", "last.png"]
    assert len(result["errors"]) == 1
    assert set(result["errors"][0]) == {"index", "filename", "code", "message"}
    assert result["errors"][0]["index"] == 1
    assert result["errors"][0]["filename"] == "bad.jpg"
    assert result["errors"][0]["code"] == "invalid_image"
    assert staff_client.get("/api/products").json()["total"] == 2
    settings.MAX_FILES_PER_UPLOAD = 1
    assert staff_client.post("/api/products", files=[("files", ("a.png", tiny_png)), ("files", ("b.png", tiny_png))]).status_code == 422


def test_all_invalid_upload_reports_per_file_errors(staff_client, settings):
    response = staff_client.post("/api/products", files=[("files", ("bad.png", b"bad")), ("files", ("folder/bad.jpg", b"bad"))])
    assert response.status_code == 422
    error = response.json()["error"]
    assert set(error) == {"code", "message", "errors"}
    assert error["code"] == "invalid_image"
    assert [e["index"] for e in error["errors"]] == [0, 1]
    assert [e["filename"] for e in error["errors"]] == ["bad.png", "bad.jpg"]
    assert staff_client.get("/api/products").json()["total"] == 0
    assert not list((settings.DATA_DIR / "images").rglob("*.*"))


def test_ownership_every_product_image_mutation(staff_client, second_staff_client, tiny_png):
    product = upload(staff_client, tiny_png)
    foreign = second_staff_client
    prefix = f'/api/products/{product["id"]}'
    assert foreign.get(prefix).status_code == 404
    assert foreign.get(product["images"][0]["thumb_url"]).status_code == 404
    assert foreign.get(product["images"][0]["full_url"]).status_code == 404
    assert foreign.patch(prefix, json={"expected_updated_at": product["updated_at"], "sku": "1"}).status_code == 404
    assert foreign.post(prefix + "/revisions", json={"base_revision_id": None, "title": "foo"}).status_code == 404
    assert foreign.post(prefix + "/approve", json={"revision_id": str(uuid4())}).status_code == 404
    assert foreign.post(prefix + "/reject", json={"revision_id": str(uuid4())}).status_code == 404
    assert foreign.delete(prefix).status_code == 404
    assert foreign.get("/api/products").json()["total"] == 0
    other = upload(foreign, tiny_png)
    assert foreign.post("/api/products/merge", json={"product_ids": [other["id"], product["id"]], "expected_updated_at": {other["id"]: other["updated_at"], product["id"]: product["updated_at"]}}).status_code == 404


def test_revision_edit_stale_optimism_and_approval(staff_client, tiny_png):
    product = upload(staff_client, tiny_png)
    product = save(staff_client, product)
    revision = product["current_revision"]
    assert not revision["stale"] and not revision["errors"]
    url = f'/api/products/{product["id"]}'
    assert staff_client.post(url + "/approve", json={"revision_id": revision["id"]}).json()["error"]["code"] == "warnings_unacknowledged"
    response = staff_client.post(url + "/approve", json={"revision_id": revision["id"], "acknowledged": True})
    assert response.status_code == 200
    product = response.json()["product"]
    response = staff_client.post(url + "/revisions", json={"base_revision_id": revision["id"], "title": "Different mountain shirt"})
    assert response.status_code == 201
    changed = response.json()["product"]
    assert changed["current_revision"]["stale"] and changed["current_revision"]["approval_state"] == "draft"
    assert staff_client.post(url + "/approve", json={"revision_id": changed["current_revision_id"], "acknowledged": True}).status_code == 409
    assert staff_client.post(url + "/revisions", json={"base_revision_id": revision["id"], "description": "change"}).status_code == 409
    assert staff_client.patch(url, json={"expected_updated_at": product["updated_at"], "sku": "0002"}).status_code == 409
    response = staff_client.patch(url, json={"expected_updated_at": changed["updated_at"], "sku": "0002"})
    assert response.status_code == 200 and response.json()["sku"] == "0002"
    assert response.json()["current_revision_id"] == changed["current_revision_id"]


def test_facts_edit_new_stale_revision_and_validation_errors(staff_client, tiny_png):
    product = save(staff_client, upload(staff_client, tiny_png))
    url = f'/api/products/{product["id"]}'
    response = staff_client.patch(url, json={"expected_updated_at": product["updated_at"], "verified_facts": {"material": "cotton"}})
    updated = response.json()
    assert response.status_code == 200
    assert updated["current_revision_id"] != product["current_revision_id"]
    assert updated["current_revision"]["stale"]
    product = save(staff_client, updated, title="Official shirt", tags=["one"])
    assert product["current_revision"]["errors"]
    assert staff_client.post(url + "/approve", json={"revision_id": product["current_revision_id"], "acknowledged": True}).status_code == 422
    assert staff_client.patch(url, json={"expected_updated_at": product["updated_at"], "sku": None}).status_code == 422


def test_merge_order_limits_versions_and_history(staff_client, tiny_png, settings):
    products = [upload(staff_client, tiny_png, f"{i}.png") for i in range(3)]
    body = {"product_ids": [p["id"] for p in products], "expected_updated_at": {p["id"]: p["updated_at"] for p in products}}
    bad = {**body, "expected_updated_at": {}}
    assert staff_client.post("/api/products/merge", json=bad).status_code == 409
    settings.MAX_IMAGES_PER_PRODUCT = 2
    assert staff_client.post("/api/products/merge", json=body).status_code == 422
    settings.MAX_IMAGES_PER_PRODUCT = 4
    response = staff_client.post("/api/products/merge", json=body)
    assert response.status_code == 200, response.text
    target = response.json()
    assert target["id"] == products[0]["id"]
    assert [im["original_name"] for im in target["images"]] == ["0.png", "1.png", "2.png"]
    assert staff_client.get("/api/products").json()["total"] == 1
    source = save(staff_client, upload(staff_client, tiny_png))
    response = staff_client.post("/api/products/merge", json={"product_ids": [target["id"], source["id"]], "expected_updated_at": {p["id"]: p["updated_at"] for p in (target, source)}})
    assert response.status_code == 409


def test_refresh_delegates_exact_title_and_no_title_409(staff_client, tiny_png, db):
    product = upload(staff_client, tiny_png)
    url = f'/api/products/{product["id"]}/refresh'
    assert staff_client.post(url, json={"revision_id": "none", "idempotency_key": "k", "confirm_quota": True}).status_code == 409
    product = save(staff_client, product)
    body = {"revision_id": product["current_revision_id"], "idempotency_key": "k", "confirm_quota": True}
    response = staff_client.post(url, json=body)
    assert response.status_code == 202
    result = response.json()
    assert result["accepted"] == 1
    job = result["items"][0]
    assert job["mode"] == "refresh_from_title" and job["product_id"] == product["id"]
    assert "input_snapshot_json" not in job and "system_prompt" not in response.text
    snapshot = json.loads(db.execute("SELECT input_snapshot_json FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
    assert snapshot["task_data"]["approved_title"] == product["current_revision"]["title"]
    assert staff_client.post(url, json={**body, "confirm_quota": False}).status_code == 422


def test_reject_current_audit_and_csrf(staff_client, tiny_png, db):
    product = save(staff_client, upload(staff_client, tiny_png))
    url = f'/api/products/{product["id"]}/reject'
    body = {"revision_id": product["current_revision_id"], "reason": "Needs correction"}
    assert staff_client.post(url, json={**body, "revision_id": str(uuid4())}).json()["error"]["code"] == "revision_not_current"
    csrf = staff_client.headers.pop("X-CSRF-Token")
    assert staff_client.post(url, json=body).status_code == 403
    staff_client.headers["X-CSRF-Token"] = csrf
    response = staff_client.post(url, json=body)
    assert response.status_code == 200
    assert response.json()["revision"]["approval_state"] == "rejected"
    assert response.json()["product"]["current_revision"] == response.json()["revision"]
    audit = db.execute("SELECT * FROM audit_logs WHERE action='listing.reject'").fetchone()
    assert json.loads(audit["sanitized_details_json"])["reason"] == "Needs correction"


def test_delete_removes_private_files(staff_client, tiny_png, settings):
    product = save(staff_client, upload(staff_client, tiny_png))
    response = staff_client.delete(f'/api/products/{product["id"]}')
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert staff_client.get(f'/api/products/{product["id"]}').status_code == 404
    assert not list((settings.DATA_DIR / "images" / product["id"]).glob("*"))

def insert_job(db, product, *, state="queued"):
    job_id = str(uuid4())
    now = product["updated_at"]
    db.execute("""INSERT INTO jobs(id,user_id,product_id,base_revision_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""", (job_id, product["owner_id"], product["id"], product["current_revision_id"], "generate_all", state, str(uuid4()), "{}", now, now))
    return job_id


def test_active_null_revision_blocks_inputs_manual_delete_merge(staff_client, tiny_png, db):
    product = upload(staff_client, tiny_png)
    other = upload(staff_client, tiny_png)
    insert_job(db, product)
    url = f'/api/products/{product["id"]}'
    assert staff_client.patch(url, json={"expected_updated_at": product["updated_at"], "verified_facts": {"size": "large"}}).status_code == 409
    assert staff_client.post(url + "/revisions", json={"base_revision_id": None, "title": "changed"}).status_code == 409
    assert staff_client.delete(url).status_code == 409
    response = staff_client.post("/api/products/merge", json={"product_ids": [product["id"], other["id"]], "expected_updated_at": {p["id"]: p["updated_at"] for p in (product, other)}})
    assert response.status_code == 409
    # Non-input changes remain available without losing active work.
    assert staff_client.patch(url, json={"expected_updated_at": product["updated_at"], "sku": "0007"}).status_code == 200


def test_delete_historical_jobs_preserves_quota(staff_client, tiny_png, db):
    product = save(staff_client, upload(staff_client, tiny_png))
    job_id = insert_job(db, product, state="succeeded")
    attempt_id = str(uuid4())
    db.execute("""INSERT INTO api_attempts(id,job_id,user_id,mode,project_label,model,started_at,quota_date,result_code)
                  VALUES(?,?,?,'generate_all','project','gemini-3.1-flash-lite',?,'2026-12-03','success')""", (attempt_id, job_id, product["owner_id"], product["updated_at"]))
    response = staff_client.delete(f'/api/products/{product["id"]}')
    assert response.status_code == 200, response.text
    attempt = db.execute("SELECT * FROM api_attempts WHERE id=?", (attempt_id,)).fetchone()
    assert attempt is not None and attempt["job_id"] is None and attempt["result_code"] == "success"


def test_admin_visibility_and_foreign_image_id(staff_client, admin_client, tiny_png):
    first = upload(staff_client, tiny_png)
    second = upload(staff_client, tiny_png)
    assert admin_client.get(f'/api/products/{first["id"]}').status_code == 200
    assert admin_client.get(first["images"][0]["full_url"]).status_code == 200
    assert admin_client.get("/api/products").json()["total"] == 2
    assert staff_client.get(f'/api/products/{first["id"]}/images/{second["images"][0]["id"]}/full').status_code == 404
    assert staff_client.get("/api/products", params={"owner_id": first["owner_id"]}).status_code == 403


def test_sku_mapping_preserves_zeroes_and_rejects_bad_requests(staff_client, tiny_png):
    response = staff_client.post("/api/products", files={"files": ("a.png", tiny_png)}, data={"sku_map": '{"a.png":"00004"}', "verified_facts": '{"type":"shirt"}'})
    assert response.status_code == 201 and response.json()["items"][0]["sku"] == "00004"
    for invalid in ("[]", '{"a.png":12}', "not JSON"):
        assert staff_client.post("/api/products", files={"files": ("a.png", tiny_png)}, data={"sku_map": invalid}).status_code == 422
    product = response.json()["items"][0]
    assert staff_client.patch(f'/api/products/{product["id"]}', json={"expected_updated_at": product["updated_at"], "unexpected": "x"}).status_code == 422


def test_decode_releases_event_loop_and_sqlite_writer(staff_client, tiny_png, settings, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from app.db import connect, tx_immediate
    from app.services import images

    started = threading.Event()
    release = threading.Event()
    original = images.process_image

    def controlled_decode(*args, **kwargs):
        # A running event loop here means CPU work was executed by the async handler.
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        with closing(connect(settings)) as conn:
            conn.execute("PRAGMA busy_timeout=100")
            with tx_immediate(conn):
                conn.execute("SELECT 1")
        started.set()
        assert release.wait(5), "HTTP event loop did not serve another request during image processing"
        return original(*args, **kwargs)

    monkeypatch.setattr(images, "process_image", controlled_decode)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(staff_client.post, "/api/products", files={"files": ("one.png", tiny_png)})
        try:
            assert started.wait(3), "Image staging did not reach an unlocked worker thread"
            assert staff_client.get("/api/profiles").status_code == 200
            assert not pending.done()
        finally:
            release.set()
        response = pending.result(timeout=5)
    assert response.status_code == 201
    assert response.json()["errors"] == []


def test_upload_db_failure_rolls_back_and_cleans_files(staff_client, tiny_png, settings, db):
    db.execute("""CREATE TRIGGER fail_upload BEFORE INSERT ON products WHEN NEW.display_name='fail.png'
                  BEGIN SELECT RAISE(ABORT,'test insert failure'); END""")
    response = staff_client.post("/api/products", files=[("files", ("good.png", tiny_png)), ("files", ("fail.png", tiny_png))])
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "test insert failure" not in response.text
    assert db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM product_images").fetchone()[0] == 0
    assert not list((settings.DATA_DIR / "images").rglob("*.*"))


def test_upload_bounded_reads(staff_client, tiny_png, settings, monkeypatch):
    from starlette.datastructures import UploadFile
    sizes = []
    original = UploadFile.read
    async def measured_read(self, size=-1):
        sizes.append(size)
        return await original(self, size)
    monkeypatch.setattr(UploadFile, "read", measured_read)
    settings.IMAGE_MAX_BYTES = len(tiny_png) + 5
    response = staff_client.post("/api/products", files=[("files", ("too-large.png", b"x" * (settings.IMAGE_MAX_BYTES + 100))), ("files", ("valid.png", tiny_png))])
    assert response.status_code == 201
    assert len(response.json()["items"]) == 1 and response.json()["errors"][0]["index"] == 0
    assert sizes == [settings.IMAGE_MAX_BYTES + 1] * 2


def test_purged_full_returns_410_thumb_survives_and_refresh_is_blocked(staff_client, second_staff_client, tiny_png, settings, db, fake_clock, monkeypatch):
    from datetime import timedelta
    from app.services.images import cleanup_retention
    product = save(staff_client, upload(staff_client, tiny_png))
    old_time = (fake_clock.now_utc() - timedelta(days=31)).isoformat(timespec="microseconds")
    db.execute("UPDATE products SET updated_at=? WHERE id=?", (old_time, product["id"]))
    cleanup_retention(settings=settings, clock=fake_clock, retention_days=30, active_product_ids=[])
    image = product["images"][0]
    response = staff_client.get(image["full_url"])
    assert response.status_code == 410 and response.json()["error"]["code"] == "image_purged"
    assert staff_client.get(image["thumb_url"]).status_code == 200
    assert second_staff_client.get(image["full_url"]).status_code == 404
    assert staff_client.get(f'/api/products/{product["id"]}').json()["current_revision_id"] == product["current_revision_id"]
    def unexpected_enqueue(**kwargs):
        raise AssertionError("Purged images must be rejected before enqueue")
    monkeypatch.setattr("app.routes.products.queue.enqueue_jobs", unexpected_enqueue)
    response = staff_client.post(f'/api/products/{product["id"]}/refresh', json={"revision_id": product["current_revision_id"], "idempotency_key": "purged", "confirm_quota": True})
    assert response.status_code == 422 and response.json()["error"]["code"] == "images_required"


def test_patch_product_type_drives_new_job_snapshot_and_cache_key(staff_client, tiny_png, db, fake_gemini):
    product = upload(staff_client, tiny_png, "shirt.png")
    assert product["product_type"] == "Auto"
    patched = staff_client.patch(
        f'/api/products/{product["id"]}',
        json={"expected_updated_at": product["updated_at"], "product_type": "áo"},
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["product_type"] == "áo"

    job_resp = staff_client.post(
        "/api/jobs",
        json={"product_ids": [updated["id"]], "mode": "generate_all", "idempotency_key": uuid4().hex, "confirm_quota": True},
    )
    assert job_resp.status_code == 202, job_resp.text
    job = job_resp.json()["items"][0]
    snapshot = json.loads(db.execute("SELECT input_snapshot_json FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
    assert snapshot["task_data"]["product_type"] == "áo"
    assert "task_data.product_type" in snapshot["prompt"]["system_prompt"]
    assert fake_gemini.calls == []

    # Cancel pending job, save a revision, then patch product_type again -> stale copy + distinct cache key.
    assert staff_client.post(f'/api/jobs/{job["id"]}/cancel', json={}).status_code == 200
    with_rev = save(staff_client, updated)
    patched2 = staff_client.patch(
        f'/api/products/{with_rev["id"]}',
        json={"expected_updated_at": with_rev["updated_at"], "product_type": "Hoodie"},
    )
    assert patched2.status_code == 200
    updated2 = patched2.json()
    assert updated2["product_type"] == "Hoodie"
    assert updated2["current_revision"]["stale"] is True

    job_resp2 = staff_client.post(
        "/api/jobs",
        json={"product_ids": [updated2["id"]], "mode": "generate_all", "idempotency_key": uuid4().hex, "confirm_quota": True},
    )
    assert job_resp2.status_code == 202
    job2 = job_resp2.json()["items"][0]
    snapshot2 = json.loads(db.execute("SELECT input_snapshot_json FROM jobs WHERE id=?", (job2["id"],)).fetchone()[0])
    assert snapshot2["task_data"]["product_type"] == "Hoodie"
    assert snapshot2["cache_key"] != snapshot["cache_key"]
