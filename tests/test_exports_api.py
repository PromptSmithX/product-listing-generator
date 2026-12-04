import json

from app.services.export import COLUMNS


def listing(client, raw, *, approved=False):
    response = client.post("/api/products", files={"files": ("=formula.png", raw)}, data={"sku_map": json.dumps({"=formula.png": "00001"})})
    assert response.status_code == 201, response.text
    product = response.json()["items"][0]
    response = client.post(f'/api/products/{product["id"]}/revisions', json={"base_revision_id": None, "title": "Mountain shirt", "description": "A grounded mountain design shirt for your outdoor adventures. " * 3,
                       "tags": [f"tag {i}" for i in range(13)], "confirm_consistent": True})
    assert response.status_code == 201, response.text
    product = response.json()["product"]
    if approved:
        response = client.post(f'/api/products/{product["id"]}/approve', json={"revision_id": product["current_revision_id"], "acknowledged": True})
        assert response.status_code == 200, response.text
        product = response.json()["product"]
    return product


def test_preview_approved_only_and_draft_status(staff_client, tiny_png):
    draft = listing(staff_client, tiny_png)
    approved = listing(staff_client, tiny_png, approved=True)
    response = staff_client.post("/api/exports/preview", json={})
    assert response.status_code == 200
    preview = response.json()
    assert set(preview) == {"columns", "rows", "row_count", "include_drafts"}
    assert preview["columns"] == COLUMNS and preview["row_count"] == 1
    assert preview["rows"][0]["status"] == "approved"
    assert set(preview["rows"][0]) == set(COLUMNS)
    assert preview["rows"][0]["sku"] == "00001"
    assert isinstance(preview["rows"][0]["tags"], list)
    assert isinstance(preview["rows"][0]["warnings"], list)
    assert staff_client.get("/api/exports/preview", params={"include_drafts": True}).json()["row_count"] == 2
    stale = staff_client.patch(f'/api/products/{approved["id"]}', json={"expected_updated_at": approved["updated_at"], "language": "vi-VN"})
    assert stale.status_code == 200
    assert staff_client.post("/api/exports/preview", json={}).json()["row_count"] == 0
    included = staff_client.post("/api/exports/preview", json={"include_drafts": True}).json()
    assert {row["status"] for row in included["rows"]} == {"stale", "draft"}


def test_create_csv_download_history_and_record(staff_client, tiny_png, db, fake_gemini):
    listing(staff_client, tiny_png, approved=True)
    response = staff_client.post("/api/exports", json={"format": "csv", "filters": {}})
    assert response.status_code == 201, response.text
    export = response.json()
    assert set(export) == {"id", "user_id", "format", "filters", "row_count", "filename", "created_at", "download_url"}
    assert export["filters"] == {"product_ids": None, "include_drafts": False, "owner_id": None}
    download = staff_client.get(export["download_url"])
    assert download.status_code == 200 and download.content.startswith(b"\xef\xbb\xbf")
    assert b"'=formula.png" in download.content and b"00001" in download.content
    assert export["filename"] in download.headers["content-disposition"]
    assert staff_client.get("/api/exports").json()["items"] == [export]
    assert db.execute("SELECT row_count FROM exports WHERE id=?", (export["id"],)).fetchone()[0] == 1
    assert db.execute("SELECT original_name FROM product_images").fetchone()[0] == "=formula.png"
    assert not fake_gemini.calls


def test_exports_foreign_ids_and_download(staff_client, second_staff_client, tiny_png):
    product = listing(staff_client, tiny_png, approved=True)
    export = staff_client.post("/api/exports", json={"format": "json"}).json()
    assert second_staff_client.get(export["download_url"]).status_code == 404
    for endpoint in ("/api/exports", "/api/exports/preview"):
        body = {"product_ids": [product["id"]], "include_drafts": True}
        if endpoint == "/api/exports":
            body = {"format": "json", "filters": body}
        assert second_staff_client.post(endpoint, json=body).status_code == 404
    assert second_staff_client.get("/api/exports").json()["total"] == 0
    assert second_staff_client.post("/api/exports/preview", json={}).json()["row_count"] == 0
    assert second_staff_client.post("/api/exports", json={"format": "csv"}).json()["error"]["code"] == "empty_export"
    assert second_staff_client.post("/api/exports/preview", json={"owner_id": product["owner_id"]}).status_code == 403


def test_json_xlsx_downloads_and_purged_file(staff_client, tiny_png, settings):
    product = listing(staff_client, tiny_png)
    for format in ("json", "xlsx"):
        response = staff_client.post("/api/exports", json={"format": format, "filters": {"product_ids": [product["id"]], "include_drafts": True}})
        assert response.status_code == 201, response.text
        export = response.json()
        download = staff_client.get(export["download_url"])
        assert download.status_code == 200
        if format == "json":
            assert isinstance(download.json()[0]["tags"], list)
            assert download.json()[0]["status"] == "draft"
        else:
            assert download.content[:2] == b"PK"
        (settings.DATA_DIR / "exports" / export["filename"]).unlink()
        assert staff_client.get(export["download_url"]).status_code == 404


def test_per_profile_tag_delimiter(staff_client, tiny_png, db):
    product = listing(staff_client, tiny_png, approved=True)
    revision = db.execute("SELECT profile_snapshot_json FROM listing_revisions WHERE id=?", (product["current_revision_id"],)).fetchone()
    profile = json.loads(revision[0])
    profile["tag_delimiter"] = " | "
    db.execute("UPDATE listing_revisions SET profile_snapshot_json=? WHERE id=?", (json.dumps(profile), product["current_revision_id"]))
    export = staff_client.post("/api/exports", json={"format": "csv"}).json()
    download = staff_client.get(export["download_url"])
    assert b"tag 0 | tag 1" in download.content


def test_preview_limit_and_admin_explicit_foreign_selection(staff_client, admin_client, tiny_png):
    products = [listing(staff_client, tiny_png, approved=True) for _ in range(6)]
    preview = staff_client.post("/api/exports/preview", json={}).json()
    assert preview["row_count"] == 6 and len(preview["rows"]) == 5
    body = {"format": "json", "filters": {"product_ids": [products[0]["id"]]}}
    response = admin_client.post("/api/exports", json=body)
    assert response.status_code == 201, response.text
    assert admin_client.get(response.json()["download_url"]).status_code == 200
    # Admin does not inherit the creator's export ownership implicitly.
    assert staff_client.get(response.json()["download_url"]).status_code == 404
