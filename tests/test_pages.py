from starlette.requests import Request

from app.routes.pages import templates


def test_anonymous_page_redirects_and_login(client):
    for path in ("/", "/admin"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
    response = client.get("/login")
    assert response.status_code == 200
    assert 'lang="vi"' in response.text
    assert "Đăng nhập" in response.text
    assert "script-src 'self'" in response.headers["content-security-policy"]


def test_staff_workspace_and_forbidden_admin(staff_client, fake_gemini):
    assert staff_client.get("/").status_code == 200
    response = staff_client.get("/admin")
    assert response.status_code == 403
    assert "Trang dành cho quản trị viên" in response.text
    assert fake_gemini.calls == []


def test_admin_pages_have_no_secrets(admin_client, settings, fake_gemini):
    for path in ("/", "/admin"):
        response = admin_client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert settings.APP_SECRET_KEY.get_secret_value() not in response.text
        assert "MOCK MODE" in response.text
        assert "Ground your output" not in response.text
    assert fake_gemini.calls == []


def test_template_title_autoescape(app):
    request = Request({"type": "http", "app": app, "scheme": "http", "server": ("testserver", 80), "path": "/", "root_path": "", "router": app.router, "headers": []})
    rendered = templates.get_template("workspace.html").render(request=request, user={"username": "staff", "role": "staff"},
                model="mock", mock=True, app_rpm=12, app_rpd=480, initial_title="<script>alert('x')</script>")
    assert "&lt;script&gt;" in rendered
    assert "<script>alert(" not in rendered


def test_static_files_are_local(client):
    for path in ("app.css", "common.js", "app.js", "admin.js", "login.js"):
        response = client.get("/static/" + path)
        assert response.status_code == 200
        assert "script-src 'self'" in response.headers["content-security-policy"]
