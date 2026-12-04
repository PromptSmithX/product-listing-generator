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
    for path in ("app.css", "common.js", "app.js", "overrides.js", "admin.js", "login.js"):
        response = client.get("/static/" + path)
        assert response.status_code == 200
        assert "script-src 'self'" in response.headers["content-security-policy"]


def test_workspace_exposes_apply_button_product_type_datalist_inline_and_generate_dialog(staff_client):
    import re

    html = staff_client.get("/").text
    config_match = re.search(r'<div class="configuration">(.*?)</div>', html, re.S)
    assert config_match
    config_html = config_match.group(1)
    assert 'id="apply-settings"' in config_html
    details_match = re.search(r'<details class="facts-details">.*?</details>', config_html, re.S)
    assert details_match
    assert 'id="apply-settings"' not in details_match.group(0)

    assert 'id="product-type-options"' in html
    for suggestion in ("T-Shirt", "Sweatshirt", "Hoodie", "Tank Top", "Mug", "Poster", "Canvas", "Tote Bag", "Phone Case", "Sticker"):
        assert f'value="{suggestion}"' in html
    assert 'id="product-type" list="product-type-options"' in html
    assert 'id="review-product-type" list="product-type-options"' in html
    assert "<th>Loại sản phẩm</th>" in html
    assert 'id="generate-dialog"' in html
    assert 'id="generate-settings-summary"' in html
    assert 'id="generate-apply-settings" type="checkbox"' in html

    app_js = staff_client.get("/static/app.js").text
    assert "inlineField(product, 'product_type'" in app_js
    assert "review-product-type" in app_js
    assert "confirmGenerate(" in app_js
    assert "Áp dụng thiết lập đang chọn cho" in app_js
    assert "planGenerateOverrides(candidates, toolbar)" in app_js
    assert "patchProduct(product, patch)" in app_js


def test_toolbar_override_plan_never_resets_specific_type_to_auto():
    import json
    import shutil
    import subprocess
    from app.config import ROOT_DIR

    overrides_path = (ROOT_DIR / "app/static/overrides.js").as_posix()
    node_bin = shutil.which("node")
    if node_bin:
        script = f"""
import assert from 'node:assert/strict';
import {{ planGenerateOverrides, computeProductPatch }} from 'file://{overrides_path}';

const hoodie = {{ id: '1', profile_id: 'general-en', language: 'en-US', product_type: 'Hoodie' }};
const autoProd = {{ id: '2', profile_id: 'general-en', language: 'en-US', product_type: 'Auto' }};

// 1. Toolbar Auto + product Hoodie -> no override by default, no patch.
const autoToolbar = {{ profile_id: 'general-en', language: 'en-US', product_type: 'Auto' }};
const p1 = planGenerateOverrides([hoodie], autoToolbar);
assert.equal(p1.items.length, 0);
assert.equal(p1.defaultChecked, false);
assert.deepEqual(computeProductPatch(hoodie, autoToolbar), {{}});

// 2. Toolbar Auto + different language + product Hoodie -> only language patch, never product_type Auto, default unchecked.
const langToolbar = {{ profile_id: 'general-en', language: 'vi-VN', product_type: 'Auto' }};
const p2 = planGenerateOverrides([hoodie], langToolbar);
assert.equal(p2.items.length, 1);
assert.deepEqual(p2.items[0].patch, {{ language: 'vi-VN' }});
assert.equal(p2.defaultChecked, false);

// 3. Toolbar non-Auto ('áo') + product Auto -> product_type patch only, default checked.
const shirtToolbar = {{ profile_id: 'general-en', language: 'en-US', product_type: 'áo' }};
const p3 = planGenerateOverrides([autoProd], shirtToolbar);
assert.equal(p3.items.length, 1);
assert.deepEqual(p3.items[0].patch, {{ product_type: 'áo' }});
assert.equal(p3.defaultChecked, true);

// 4. Toolbar non-Auto ('Hoodie') + product Hoodie + different language -> language only, default unchecked.
const p4 = planGenerateOverrides([hoodie], {{ profile_id: 'general-en', language: 'vi-VN', product_type: 'Hoodie' }});
assert.equal(p4.items.length, 1);
assert.deepEqual(p4.items[0].patch, {{ language: 'vi-VN' }});
assert.equal(p4.defaultChecked, false);

// 5. Mixed candidates with toolbar 'Hoodie' -> only Auto product patched, default checked.
const p5 = planGenerateOverrides([hoodie, autoProd], {{ profile_id: 'general-en', language: 'en-US', product_type: 'Hoodie' }});
assert.equal(p5.items.length, 1);
assert.equal(p5.items[0].product.id, '2');
assert.deepEqual(p5.items[0].patch, {{ product_type: 'Hoodie' }});
assert.equal(p5.defaultChecked, true);
console.log(JSON.stringify({{ ok: true }}));
"""
        proc = subprocess.run([node_bin, "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
        assert json.loads(proc.stdout)["ok"] is True
    else:
        source = (ROOT_DIR / "app/static/overrides.js").read_text(encoding="utf-8")
        assert "!isAutoProductType(toolbarType) && toolbarType !== productType" in source
        assert "defaultChecked: hasProductTypeOverride" in source
