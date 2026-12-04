from contextlib import closing

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from app.auth import hash_password, require_admin, require_user, token_hash, verify_password
from app.db import connect, tx_immediate


def test_hash_is_argon2id():
    encoded = hash_password("a-long-password")
    assert encoded.startswith("$argon2id$")
    assert verify_password("a-long-password", encoded)
    assert not verify_password("wrong", encoded)
    assert not verify_password("wrong", "invalid-hash")
    with pytest.raises(ValueError):
        hash_password("short")


def test_login_me_logout(client, create_user, login, settings):
    user = create_user()
    assert client.get("/api/auth/me").status_code == 401
    csrf = login(client)
    raw_token = client.cookies["plg_session"]
    me = client.get("/api/auth/me")
    assert me.json() == {"user": user, "csrf_token": csrf}
    with closing(connect(settings)) as conn:
        session = conn.execute("SELECT * FROM sessions").fetchone()
        assert session["id_hash"] == token_hash(raw_token)
        assert raw_token not in str(dict(session))
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert client.post("/api/auth/logout", headers=[(b"X-CSRF-Token", b"\xff")]).status_code == 403
    response = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    client.cookies.set("plg_session", raw_token)
    assert client.get("/api/auth/me").status_code == 401


def test_cookie_flags(client, create_user, app):
    create_user()
    response = client.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=43200" in cookie
    assert "secure" not in cookie
    with TestClient(app, base_url="https://testserver") as https:
        response = https.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"})
        assert "secure" in response.headers["set-cookie"].lower()


def test_expiry(client, create_user, login, fake_clock):
    create_user()
    login(client)
    fake_clock.advance(43200)
    assert client.get("/api/auth/me").status_code == 401


def test_disabled_users_and_generic_errors(client, create_user, login, settings):
    user = create_user()
    login(client)
    with tx_immediate(settings=settings) as conn:
        conn.execute("UPDATE users SET active=0 WHERE id=?", (user["id"],))
    assert client.get("/api/auth/me").status_code == 401
    disabled = client.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"})
    unknown = client.post("/api/auth/login", json={"username": "unknown", "password": "test-password-123"})
    bad = client.post("/api/auth/login", json={"username": "staff", "password": "wrong"})
    assert disabled.status_code == unknown.status_code == bad.status_code == 401
    assert disabled.json() == unknown.json() == bad.json()


def test_login_rate_limit_window(client, create_user, fake_clock):
    create_user()
    for _ in range(10):
        response = client.post("/api/auth/login", json={"username": "staff", "password": "wrong"})
        assert response.status_code == 401
    assert client.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"}).status_code == 429
    fake_clock.advance(901)
    assert client.post("/api/auth/login", json={"username": "staff", "password": "test-password-123"}).status_code == 200


def test_role_dependencies_and_csrf_all_verbs(app, create_user, login):
    @app.get("/test/admin")
    def admin_only(user=Depends(require_admin)):
        return {"id": user["id"]}

    @app.api_route("/test/unsafe", methods=["POST", "PUT", "PATCH", "DELETE"])
    def unsafe(user=Depends(require_user)):
        return {"ok": True}

    create_user("staff")
    create_user("admin")
    with TestClient(app) as staff:
        csrf = login(staff)
        assert staff.get("/test/admin").status_code == 403
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert staff.request(method, "/test/unsafe").status_code == 403
            assert staff.request(method, "/test/unsafe", headers={"X-CSRF-Token": csrf}).status_code == 200
    with TestClient(app) as admin:
        login(admin, "admin")
        assert admin.get("/test/admin").status_code == 200


def test_sessions_do_not_accept_another_users_csrf(app, staff_client, second_staff_client):
    first = staff_client.get("/api/auth/me").json()
    second = second_staff_client.get("/api/auth/me").json()
    assert first["user"]["id"] != second["user"]["id"]
    assert staff_client.post("/api/auth/logout", headers={"X-CSRF-Token": second["csrf_token"]}).status_code == 403


def test_error_envelopes_headers_and_body_cap(client, app, settings):
    response = client.get("/no-such-route")
    assert response.status_code == 404
    assert set(response.json()) == {"error"}
    assert set(response.json()["error"]) == {"code", "message"}
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "'unsafe-inline'" not in response.headers["Content-Security-Policy"]
    assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 422
    response = client.post("/api/auth/login", headers={"Content-Length": str(settings.upload_max_bytes + 1)})
    assert response.status_code == 413


def test_internal_errors_sanitized(app, create_user):
    @app.get("/test/failure")
    def failure():
        raise RuntimeError("API_KEY=must-not-leak")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/test/failure")
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal_error", "message": "An internal error occurred."}}
    assert "must-not-leak" not in response.text


def test_streamed_body_cap_without_content_length(client, settings):
    # A client may omit Content-Length (chunked transfer); actual bytes still count.
    settings.IMAGE_MAX_BYTES = 32
    settings.MAX_FILES_PER_UPLOAD = 1

    def chunks():
        yield b'{"username":"'
        yield b"a" * (settings.upload_max_bytes + 1)
        yield b'","password":"irrelevant"}'
    response = client.post("/api/auth/login", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "body_too_large"
