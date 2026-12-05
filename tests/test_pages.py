def test_simple_screen_without_login(client, fake_gemini):
    response = client.get('/')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    html = response.text
    for item in ('key-card', 'image-card', 'product-type', 'generate-all', 'export-excel', 'key-drop-overlay'):
        assert f'id="{item}"' in html
    for text in ('Kéo thả file .txt chứa API key vào đây', 'Chọn file .txt', 'Đang có 0 key', 'Chọn ảnh', 'Loại sản phẩm', 'Tạo nội dung', 'Xuất Excel'):
        assert text in html
    assert 'lang="vi"' in html and 'meta name="csrf-token"' in html
    for removed in ('profile-select', 'language-select', 'verified-facts', 'review-panel', 'generate-dialog', 'export-dialog', 'status-filter', 'header-rpm', 'username', 'href="/admin"'):
        assert removed not in html
    assert client.get('/admin').status_code == 404
    assert client.get('/login').status_code == 404
    assert not fake_gemini.calls


def test_page_has_no_secrets_and_local_static_files(client, settings):
    html = client.get('/').text
    assert settings.APP_SECRET_KEY.get_secret_value() not in html
    assert '>MOCK<' in html
    assert 'Ground your output' not in html
    for name in ('app.css', 'common.js', 'app.js', 'desktop.js'):
        response = client.get('/static/' + name)
        assert response.status_code == 200
        assert "script-src 'self'" in response.headers['content-security-policy']
    for name in ('admin.js', 'overrides.js', 'shell.js'):
        assert client.get('/static/' + name).status_code == 404


def test_product_type_suggestions(client):
    html = client.get('/').text
    assert 'id="product-type" list="product-type-options" value="Auto"' in html
    for item in ('T-Shirt', 'Sweatshirt', 'Hoodie', 'Tank Top', 'Mug', 'Poster', 'Canvas', 'Tote Bag', 'Phone Case', 'Sticker'):
        assert f'value="{item}"' in html


def test_removed_admin_routes_return_404(admin_client):
    routes = [('GET', '/settings'), ('PATCH', '/settings'), ('GET', '/presets'), ('POST', '/presets'),
              ('GET', '/prompts'), ('POST', '/prompts'), ('POST', '/prompts/preview'), ('POST', '/prompts/import'),
              ('POST', '/prompts/old/rollback'), ('POST', '/queue/pause'), ('POST', '/queue/resume'),
              ('POST', '/queue/reset-circuit'), ('POST', '/test-api'), ('GET', '/audit'), ('GET', '/overview'), ('GET', '/exports'),
              ('GET', '/apikey'), ('POST', '/apikeys/ingest')]
    for method, path in routes:
        assert admin_client.request(method, '/api/admin' + path, json={}).status_code == 404
