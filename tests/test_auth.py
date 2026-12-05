from contextlib import closing

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient

from app.auth import require_admin, require_user
from app.db import connect, migrate


def test_local_user_without_cookie_and_idempotent_startup(client, settings):
    me = client.get('/api/auth/me')
    assert me.status_code == 200
    assert me.json()['user']['username'] == 'local'
    assert me.json()['user']['role'] == 'admin'
    assert not client.cookies and 'set-cookie' not in me.headers
    migrate(settings)
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT count(*) FROM users WHERE username='local'").fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM sessions').fetchone()[0] == 0
    for path in ('/', '/admin', '/api/products', '/api/jobs', '/api/exports', '/api/quota', '/api/profiles', '/api/admin/settings', '/api/admin/overview'):
        assert client.get(path).status_code == 200, path
    token = me.json()['csrf_token']
    for path in ('/login', '/api/auth/login', '/api/auth/logout'):
        method = 'GET' if path == '/login' else 'POST'
        assert client.request(method, path, headers={'X-CSRF-Token': token}).status_code == 404


@pytest.mark.parametrize('host', ['evil.example:8765', '127.0.0.1.evil:8765', '192.168.1.1:8765', '127.0.0.1', 'localhost', '[::1]', 'localhost:9000', '127.0.0.2:8765', 'user@localhost:8765'])
def test_bad_host(client, host):
    response = client.get('/', headers={'Host': host})
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_host'
    assert response.headers['X-Frame-Options'] == 'DENY'


@pytest.mark.parametrize('host', ['127.0.0.1:8765', 'localhost:8765', '[::1]:8765', 'LOCALHOST:8765'])
def test_loopback_hosts(client, host):
    assert client.get('/', headers={'Host': host}).status_code == 200


def test_role_dependencies_and_csrf_all_verbs(app):
    @app.get('/test/admin')
    def admin_only(user=Depends(require_admin)):
        return user

    @app.api_route('/test/unsafe', methods=['POST', 'PUT', 'PATCH', 'DELETE'])
    def unsafe(user=Depends(require_user)):
        return {'ok': True}

    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        assert client.get('/test/admin').json()['username'] == 'local'
        token = client.get('/api/auth/me').json()['csrf_token']
        for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            assert client.request(method, '/test/unsafe').status_code == 403
            assert client.request(method, '/test/unsafe', headers={'X-CSRF-Token': 'wrong'}).status_code == 403
            assert client.request(method, '/test/unsafe', headers={'X-CSRF-Token': token}).status_code == 200
        assert client.post('/test/unsafe', headers=[(b'X-CSRF-Token', b'\xff')]).status_code == 403


def test_error_envelopes_headers_and_body_cap(client, settings):
    response = client.get('/no-such-route')
    assert response.status_code == 404
    assert set(response.json()['error']) == {'code', 'message'}
    assert response.headers['X-Frame-Options'] == 'DENY'
    assert "'unsafe-inline'" not in response.headers['Content-Security-Policy']
    assert client.post('/api/jobs', headers={'Content-Length': str(settings.upload_max_bytes + 1)}).status_code == 413


def test_streamed_body_cap_without_content_length(client, app, settings):
    @app.post('/test/stream')
    async def body(request: Request):
        await request.body()
        return {'ok': True}

    settings.IMAGE_MAX_BYTES = 32
    settings.MAX_FILES_PER_UPLOAD = 1
    token = client.get('/api/auth/me').json()['csrf_token']
    response = client.post('/test/stream', content=iter([b'a' * (settings.upload_max_bytes + 1)]), headers={'X-CSRF-Token': token})
    assert response.status_code == 413


def test_internal_errors_sanitized(app):
    @app.get('/test/failure')
    def failure():
        raise RuntimeError('API_KEY=must-not-leak')

    with TestClient(app, base_url='http://127.0.0.1:8765', raise_server_exceptions=False) as client:
        response = client.get('/test/failure')
    assert response.status_code == 500
    assert 'must-not-leak' not in response.text
