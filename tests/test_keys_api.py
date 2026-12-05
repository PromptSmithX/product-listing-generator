import os
from contextlib import closing
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values
from app.db import connect, tx_immediate
from app.services import env_file


def test_key_rotation_allows_running_attempt(admin_client, settings, app, tmp_path):
    app.state.env_path = tmp_path / ".env"
    user = admin_client.get("/api/auth/me").json()["user"]
    with tx_immediate(settings=settings) as conn:
        conn.execute("INSERT INTO jobs(id,user_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at) VALUES(?,?,'test_api','running',?,'{}',?,?)", ("running-test", user["id"], "running-idem", "2026-12-04T00:00:00+00:00", "2026-12-04T00:00:00+00:00"))
    assert admin_client.put("/api/keys", json={"keys": ["safe-new-key-while-running"]}).status_code == 200
    assert app.state.env_path.exists()


def test_api_key_redaction_atomic_write_and_preserve_lines(admin_client, settings, app, tmp_path, monkeypatch):
    path = tmp_path / ".env"
    original = b"# config\r\nAPP_SECRET_KEY=keep-this\r\nexport GEMINI_API_KEY='old\nmultiline-key'\r\nOTHER='hello world'\r\n"
    path.write_bytes(original)
    app.state.env_path = path
    app.state.worker = SimpleNamespace(client=app.state.gemini_client, stop=lambda: None)
    secret = "new-unique-server-secret-9876"
    calls = []
    original_replace = os.replace
    def checked_replace(source, dest):
        assert path.read_bytes() == original
        assert str(source) != str(dest)
        assert Path(source).parent == path.parent
        calls.append((source, dest))
        original_replace(source, dest)
    from pathlib import Path
    monkeypatch.setattr(env_file.os, "replace", checked_replace)
    response = admin_client.put("/api/keys", json={"keys": [secret]})
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    assert response.json()["keys"][0]["last4"] == "9876"
    assert secret not in response.text and secret not in admin_client.get("/api/keys").text
    assert calls
    assert b"# config\r\nAPP_SECRET_KEY=keep-this\r\n" in path.read_bytes()
    assert b"OTHER='hello world'\r\n" in path.read_bytes()
    assert dotenv_values(path)["GEMINI_API_KEYS"] == secret
    assert dotenv_values(path)["GEMINI_API_KEY"] == ""
    assert settings.api_keys() == [secret]
    assert app.state.gemini_client is not None
    assert app.state.worker.client is app.state.gemini_client
    with closing(connect(settings)) as conn:
        assert secret not in "".join(r[0] for r in conn.execute("SELECT value_json FROM app_settings"))
        audit_text = "".join(r[0] for r in conn.execute("SELECT sanitized_details_json FROM audit_logs"))
        assert secret not in audit_text and "9876" not in audit_text
    assert not list(tmp_path.glob(".env-*.tmp"))


@pytest.mark.parametrize("key", ["", "  ", "bad\nkey", "bad\rkey", "bad\x00key"])
def test_bad_keys_rejected(admin_client, key):
    assert admin_client.put("/api/keys", json={"keys": [key]}).status_code == 422


def test_env_write_failure_cleans_temp_and_preserves_key(admin_client, app, tmp_path, monkeypatch, settings):
    path = tmp_path / ".env"; path.write_text("OTHER=untouched\n", encoding="utf-8")
    app.state.env_path = path
    monkeypatch.setattr(env_file.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("secret error text")))
    response = admin_client.put("/api/keys", json={"keys": ["private-new-key-long-enough"]})
    assert response.status_code == 500
    assert "secret error text" not in response.text
    assert path.read_text() == "OTHER=untouched\n"
    assert not list(tmp_path.glob(".env-*.tmp"))
    assert settings.GEMINI_API_KEY.get_secret_value() == ""
