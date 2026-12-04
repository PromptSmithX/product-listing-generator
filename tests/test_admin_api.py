import json
import os
from contextlib import closing
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values

from app.auth import authenticate, verify_password
from app.db import connect, tx_immediate
from app.routes import admin


ROUTES = [
    ("GET", "/users"), ("POST", "/users"), ("PATCH", "/users/unknown"),
    ("POST", "/users/unknown/reset-password"), ("GET", "/settings"), ("PATCH", "/settings"),
    ("GET", "/presets"), ("POST", "/presets"), ("GET", "/prompts"), ("POST", "/prompts"),
    ("POST", "/prompts/preview"), ("POST", "/prompts/import"), ("POST", "/prompts/unknown/rollback"),
    ("GET", "/apikey"), ("PUT", "/apikey"), ("POST", "/queue/pause"), ("POST", "/queue/resume"),
    ("POST", "/queue/reset-circuit"), ("POST", "/test-api"), ("GET", "/audit"), ("GET", "/exports"), ("GET", "/overview"),
]


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_admin_endpoint_requires_role(staff_client, method, path):
    response = staff_client.request(method, "/api/admin" + path, **({"json": {}} if method != "GET" else {}))
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "admin_required"


def test_all_admin_endpoints_require_session(client):
    for method, path in ROUTES:
        response = client.request(method, "/api/admin" + path, **({"json": {}} if method != "GET" else {}))
        assert response.status_code == 401


def test_every_admin_mutation_requires_csrf(admin_client):
    saved = admin_client.headers.pop("X-CSRF-Token")
    for method, path in ROUTES:
        if method == "GET":
            continue
        response = admin_client.request(method, "/api/admin" + path, json={})
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "csrf_failed"
    admin_client.headers["X-CSRF-Token"] = saved


def test_create_update_and_reset_user(admin_client, settings, fake_clock):
    secret = "my-password-secret-123"
    response = admin_client.post("/api/admin/users", json={"username": "  NewStaff ", "password": secret, "role": "staff"})
    assert response.status_code == 201
    user = response.json()
    assert user["username"] == "newstaff"
    assert set(user) == {"id", "username", "role", "active"}
    assert admin_client.post("/api/admin/users", json={"username": "newstaff", "password": secret}).status_code == 409
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"role": "admin"}).json()["role"] == "admin"
    _, _, _ = authenticate("newstaff", secret, "127.0.0.1", settings=settings, clock=fake_clock)
    authenticate("newstaff", secret, "127.0.0.2", settings=settings, clock=fake_clock)
    new_secret = "replacement-password-456"
    assert admin_client.post(f"/api/admin/users/{user['id']}/reset-password", json={"password": new_secret}).json() == {"ok": True}
    with closing(connect(settings)) as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        assert verify_password(new_secret, row["password_hash"])
        assert conn.execute("SELECT count(*) FROM sessions WHERE user_id=? AND revoked_at IS NULL", (user["id"],)).fetchone()[0] == 0
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"active": False}).json()["active"] is False
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"active": True}).json()["active"] is True
    audit = admin_client.get("/api/admin/audit").text
    assert secret not in audit and new_secret not in audit and "password_hash" not in audit


def test_admin_guardrails_and_unknown_user(admin_client):
    user = admin_client.get("/api/auth/me").json()["user"]
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"active": False}).json()["error"]["code"] == "self_disable"
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"role": "staff"}).json()["error"]["code"] == "last_admin"
    assert admin_client.patch("/api/admin/users/missing", json={"active": False}).status_code == 404
    assert admin_client.post("/api/admin/users/missing/reset-password", json={"password": "long-enough-password"}).status_code == 404
    assert admin_client.patch(f"/api/admin/users/{user['id']}", json={"role": None}).status_code == 422


@pytest.mark.parametrize("changes", [
    {"app_rpm": 16}, {"app_rpd": 501}, {"provider_rpd": 900}, {"model": "other"}, {"app_rpm": 0},
    {"app_rpd": None}, {"app_rpm": True}, {"gemini_tpm_limit": 0}, {"retention_days": 0},
    {"per_user_daily_cap": 481}, {"auto_resume_after_reset": None}, {"external_used_adjustment": None},
    {"external_used_adjustment": {"2026-12-04": -1}}, {"external_used_adjustment": {"2026-12-04": True}},
    {"external_used_adjustment": {"2026-12-04": 1.5}}, {"external_used_adjustment": {"20261204": 5}},
    {"external_used_adjustment": {"2026-02-30": 5}},
])
def test_invalid_settings_rejected(admin_client, changes):
    assert admin_client.patch("/api/admin/settings", json=changes).status_code == 422


def test_settings_update_live_instance_and_increase_only(admin_client, settings):
    body = {"app_rpm": 8, "app_rpd": 400, "gemini_tpm_limit": 1200, "retention_days": None,
            "per_user_daily_cap": 100, "auto_resume_after_reset": False, "external_used_adjustment": {"2026-12-04": 10}, "adjustment_reason": "shared_project_usage"}
    response = admin_client.patch("/api/admin/settings", json=body)
    assert response.status_code == 200, response.text
    assert settings.APP_RPM == 8 and settings.APP_RPD == 400 and settings.GEMINI_TPM_LIMIT == 1200
    assert response.json()["retention_days"] is None
    assert "adjustment_reason" not in response.json()
    assert admin_client.patch("/api/admin/settings", json={"external_used_adjustment": {"2026-12-04": 9}}).status_code == 422
    assert admin_client.patch("/api/admin/settings", json={"external_used_adjustment": {"2026-12-05": 2}}).json()["external_used_adjustment"] == {"2026-12-04": 10, "2026-12-05": 2}
    assert admin_client.patch("/api/admin/settings", json={"app_rpd": 50}).status_code == 422
    assert settings.APP_RPD == 400
    with closing(connect(settings)) as conn:
        assert json.loads(conn.execute("SELECT value_json FROM app_settings WHERE key='APP_RPM'").fetchone()[0]) == 8


def test_settings_reads_persisted_limits_after_new_process_defaults(admin_client, settings):
    assert admin_client.patch("/api/admin/settings", json={"app_rpm": 7, "app_rpd": 300}).status_code == 200
    settings.APP_RPM, settings.APP_RPD = 12, 480
    result = admin_client.get("/api/admin/settings").json()
    assert result["app_rpm"] == 7 and result["app_rpd"] == 300


def test_key_rotation_refuses_running_attempt(admin_client, settings, app, tmp_path):
    app.state.env_path = tmp_path / ".env"
    admin_client.post("/api/admin/queue/pause", json={})
    user = admin_client.get("/api/auth/me").json()["user"]
    with tx_immediate(settings=settings) as conn:
        conn.execute("INSERT INTO jobs(id,user_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at) VALUES(?,?,'test_api','running',?,'{}',?,?)", ("running-test", user["id"], "running-idem", "2026-12-04T00:00:00+00:00", "2026-12-04T00:00:00+00:00"))
    assert admin_client.put("/api/admin/apikey", json={"api_key": "must-not-be-written"}).status_code == 409
    assert not app.state.env_path.exists()


def test_api_key_redaction_atomic_write_and_preserve_lines(admin_client, settings, app, tmp_path, monkeypatch):
    path = tmp_path / ".env"
    original = b"# config\r\nAPP_SECRET_KEY=keep-this\r\nexport GEMINI_API_KEY='old\nmultiline-key'\r\nOTHER='hello world'\r\n"
    path.write_bytes(original)
    app.state.env_path = path
    app.state.worker = SimpleNamespace(client=app.state.gemini_client, stop=lambda: None)
    secret = "new-unique-server-secret-9876"
    assert admin_client.put("/api/admin/apikey", json={"api_key": secret}).status_code == 409
    assert path.read_bytes() == original
    assert admin_client.post("/api/admin/queue/pause", json={}).status_code == 200
    calls = []
    original_replace = os.replace
    def checked_replace(source, dest):
        assert path.read_bytes() == original
        assert str(source) != str(dest)
        assert Path(source).parent == path.parent
        calls.append((source, dest))
        original_replace(source, dest)
    from pathlib import Path
    monkeypatch.setattr(admin.os, "replace", checked_replace)
    response = admin_client.put("/api/admin/apikey", json={"api_key": secret})
    assert response.status_code == 200, response.text
    assert response.json() == {"configured": True, "last_four": "9876"}
    assert secret not in response.text and secret not in admin_client.get("/api/admin/apikey").text
    assert calls
    assert b"# config\r\nAPP_SECRET_KEY=keep-this\r\n" in path.read_bytes()
    assert b"OTHER='hello world'\r\n" in path.read_bytes()
    assert dotenv_values(path)["GEMINI_API_KEY"] == secret
    assert settings.GEMINI_API_KEY.get_secret_value() == secret
    assert app.state.gemini_client is not None
    assert app.state.worker.client is app.state.gemini_client
    with closing(connect(settings)) as conn:
        assert secret not in "".join(r[0] for r in conn.execute("SELECT value_json FROM app_settings"))
        audit_text = "".join(r[0] for r in conn.execute("SELECT sanitized_details_json FROM audit_logs"))
        assert secret not in audit_text and "9876" not in audit_text
    assert not list(tmp_path.glob(".env-*.tmp"))


@pytest.mark.parametrize("key", ["", "  ", "bad\nkey", "bad\rkey", "bad\x00key"])
def test_bad_keys_rejected(admin_client, key):
    assert admin_client.put("/api/admin/apikey", json={"api_key": key}).status_code == 422


def test_env_write_failure_cleans_temp_and_preserves_key(admin_client, app, tmp_path, monkeypatch, settings):
    path = tmp_path / ".env"; path.write_text("OTHER=untouched\n", encoding="utf-8")
    app.state.env_path = path
    admin_client.post("/api/admin/queue/pause", json={})
    monkeypatch.setattr(admin.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("secret error text")))
    response = admin_client.put("/api/admin/apikey", json={"api_key": "private-new-key"})
    assert response.status_code == 500
    assert "secret error text" not in response.text
    assert path.read_text() == "OTHER=untouched\n"
    assert not list(tmp_path.glob(".env-*.tmp"))
    assert settings.GEMINI_API_KEY.get_secret_value() == ""


@pytest.fixture
def prompt_services(monkeypatch):
    monkeypatch.setattr(admin.prompts, "detect_conflicts", lambda text, profile: ["conflicting constraints"] if "CONFLICT" in text else [])
    def compose(**kwargs):
        if "{{unknown}}" in kwargs["business_prompt"]:
            raise admin.ApiError(422, "preset_conflict", "invalid variable")
        return "base guardrails\n" + kwargs["business_prompt"].replace("{{language}}", kwargs["language"])
    monkeypatch.setattr(admin.prompts, "compose_prompt", compose)


def test_prompt_versions_rollback_import_and_profile_snapshots(admin_client, settings, prompt_services):
    before = admin_client.get("/api/admin/presets").json()["items"][0]
    snapshot = json.dumps({"profile": before, "prompt": {"id": "general-en-v1", "text": "private snapshotted text"}})
    user = admin_client.get("/api/auth/me").json()["user"]
    with tx_immediate(settings=settings) as conn:
        conn.execute("INSERT INTO jobs(id,user_id,mode,idempotency_key,input_snapshot_json,created_at,updated_at) VALUES(?,?,'test_api',?,?,?,?)", ("snapshot-job", user["id"], "snapshot-idem", snapshot, "2026-12-04T00:00:00+00:00", "2026-12-04T00:00:00+00:00"))
    saved = admin_client.post("/api/admin/prompts", json={"preset_id": "general-en", "text": "New {{language}}\r\nprompt"})
    assert saved.status_code == 201, saved.text
    second = saved.json(); assert second["version"] == 2
    assert second["text"] == "New {{language}}\nprompt"
    assert admin_client.get("/api/admin/presets").json()["items"][0] == before
    preview = admin_client.post("/api/admin/prompts/preview", json={"text": second["text"], "profile_id": "general-en", "profile_version": 1})
    assert preview.json()["composed_prompt"] == "base guardrails\nNew en-US\nprompt"
    rollback = admin_client.post("/api/admin/prompts/general-en-v1/rollback", json={})
    assert rollback.status_code == 201
    assert rollback.json()["version"] == 3
    assert admin_client.get("/api/admin/prompts").json()["items"][0]["id"] == rollback.json()["id"]
    imported = admin_client.post("/api/admin/prompts/import?preset_id=general-en", files={"file": ("business.md", b"Imported text", "text/markdown")})
    assert imported.status_code == 201 and imported.json()["version"] == 4
    constraints = {**before["constraints"], "title_max_chars": 150, "system_prompt_version": 2}
    changed = admin_client.post("/api/admin/presets", json={"id": before["id"], "name": before["name"], "language": before["language"], "constraints": constraints, "prompt_version_id": second["id"]})
    assert changed.status_code == 201, changed.text
    assert changed.json()["version"] == 2
    history = admin_client.get("/api/admin/presets").json()["items"]
    assert [p["active"] for p in history] == [True, False]
    assert history[1]["constraints"] == before["constraints"]
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT input_snapshot_json FROM jobs WHERE id='snapshot-job'").fetchone()[0] == snapshot
    # History rows are immutable and user/model text is excluded from audit details.
    audit = admin_client.get("/api/admin/audit").text
    assert "Imported text" not in audit and "New {{language}}" not in audit


def test_prompt_invalid_conflicts_and_imports(admin_client, prompt_services):
    for text in ("CONFLICT", "{{unknown}}", "  ", "a" * 100001):
        assert admin_client.post("/api/admin/prompts", json={"preset_id": "general-en", "text": text}).status_code == 422
    for text in ("CONFLICT", "{{unknown}}"):
        preview = admin_client.post("/api/admin/prompts/preview", json={"text": text, "profile_id": "general-en", "profile_version": 1})
        assert preview.status_code == 200 and preview.json()["errors"]
    assert admin_client.post("/api/admin/prompts/import?preset_id=general-en", files={"file": ("bad.py", b"hello")}).status_code == 422
    assert admin_client.post("/api/admin/prompts/import?preset_id=general-en", files={"file": ("bad.txt", b"\xff")}).status_code == 422
    assert admin_client.post("/api/admin/prompts/import?preset_id=general-en", files={"file": ("huge.txt", b"x" * 400001)}).status_code == 422
    assert admin_client.post("/api/admin/prompts/missing/rollback", json={}).status_code == 404
    profile = admin_client.get("/api/admin/presets").json()["items"][0]
    profile.pop("active"); profile.pop("version"); profile["language"] = "vi-VN"
    assert admin_client.post("/api/admin/presets", json=profile).status_code == 422


def test_queue_controls_do_not_clear_quota_or_backoff(admin_client, settings):
    with tx_immediate(settings=settings) as conn:
        conn.execute("UPDATE app_settings SET value_json='true' WHERE key='circuit_open'")
        conn.execute("INSERT INTO app_settings(key,value_json) VALUES('backoff_until','\"2099-01-01\"')")
    assert admin_client.post("/api/admin/queue/pause", json={}).json() == {"queue_paused": True, "circuit_open": True}
    assert admin_client.post("/api/admin/queue/resume", json={}).json() == {"queue_paused": False, "circuit_open": True}
    assert admin_client.post("/api/admin/queue/reset-circuit", json={}).json() == {"queue_paused": False, "circuit_open": False}
    with closing(connect(settings)) as conn:
        assert json.loads(conn.execute("SELECT value_json FROM app_settings WHERE key='backoff_until'").fetchone()[0]) == "2099-01-01"


def test_test_api_uses_queue_and_strips_service_secrets(admin_client, monkeypatch, fake_gemini, settings, fake_clock):
    calls = []
    def enqueue(**kwargs):
        calls.append(kwargs)
        return [{"id": "test-job", "user_id": kwargs["user"]["id"], "product_id": None, "state": "queued", "mode": "test_api", "attempts": 0,
                 "input_snapshot_json": "private-business-prompt", "result_json": None}]
    monkeypatch.setattr(admin.queue, "enqueue_jobs", enqueue)
    assert admin_client.post("/api/admin/test-api", json={"idempotency_key": "key"}).status_code == 422
    response = admin_client.post("/api/admin/test-api", json={"idempotency_key": "key", "confirm_quota": True})
    assert response.status_code == 202
    assert response.json()["job"]["id"] == "test-job"
    assert "private-business-prompt" not in response.text and "input_snapshot" not in response.text
    assert calls[0]["mode"] == "test_api" and calls[0]["product_ids"] == []
    assert calls[0]["settings"] is settings and calls[0]["clock"] is fake_clock
    assert fake_gemini.calls == []


def test_overview_delegates_to_limiter_and_exports_audit_paginate(admin_client, monkeypatch):
    calls = []
    class Limiter:
        def __init__(self, **kwargs): calls.append(kwargs)
        def snapshot(self, **kwargs): return {"remaining_today": 45, "used_today": 2}
    monkeypatch.setattr(admin, "RateLimiter", Limiter)
    response = admin_client.get("/api/admin/overview")
    assert response.status_code == 200
    assert response.json()["quota"]["remaining_today"] == 45
    assert calls
    assert admin_client.get("/api/admin/exports").json()["items"] == []
    assert admin_client.get("/api/admin/users?page_size=1").json()["total"] == 1
    assert admin_client.get("/api/admin/audit?action=missing").json()["total"] == 0
    assert admin_client.get("/api/admin/users?page=0").status_code == 422


def test_overview_includes_redacted_job_diagnostic(admin_client, settings, fake_clock, fake_gemini):
    from google.genai import errors
    from app.services.queue import Worker

    key = "AIza" + "aB_123-" * 5
    fake_gemini.push(errors.APIError(400, {"error": {"status": "INVALID_ARGUMENT", "message": f"Unknown schema field key={key}"}}))
    response = admin_client.post("/api/admin/test-api", json={"idempotency_key": "diagnostic", "confirm_quota": True})
    assert response.status_code == 202
    assert Worker(settings=settings, clock=fake_clock, gemini_client=fake_gemini).run_once()
    recent = admin_client.get("/api/admin/overview").json()["recent_errors"]
    assert len(recent) == 1 and recent[0]["error_code"] == "bad_request"
    assert "400 INVALID_ARGUMENT: Unknown schema field" in recent[0]["error_message"]
    assert "[REDACTED]" in recent[0]["error_message"] and key not in json.dumps(recent)
