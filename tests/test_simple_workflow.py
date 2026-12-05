from contextlib import closing
from io import BytesIO
from pathlib import Path
import re

from openpyxl import load_workbook

from app.db import connect
from app.services.queue import Worker
from app.services import export as export_service


def test_mock_staff_workflow_and_desktop_excel(admin_client, app, settings, fake_clock, tiny_png, tmp_path, monkeypatch):
    app.state.env_path = tmp_path / '.env'
    monkeypatch.setattr(export_service, 'user_dir', lambda: tmp_path)
    response = admin_client.post('/api/keys/ingest', json={'text': 'offline-staff-key-1234567890'})
    assert response.status_code == 200 and response.json()['added'] == 1
    uploaded = admin_client.post('/api/products', data={'product_type': 'Mug', 'language': 'en-US', 'profile_id': 'general-en'}, files=[('files', (name, tiny_png, 'image/png')) for name in ('one.png', 'two.png')])
    assert uploaded.status_code == 201
    products = uploaded.json()['items']
    assert len(products) == 2 and all(p['product_type'] == 'Mug' for p in products)
    queued = admin_client.post('/api/jobs', json={'product_ids': [p['id'] for p in products], 'idempotency_key': 'staff-generate'})
    assert queued.status_code == 202 and queued.json()['accepted'] == 2
    worker = Worker(settings=settings, clock=fake_clock, pool=app.state.key_pool)
    assert worker.run_once()
    fake_clock.advance(5)
    assert worker.run_once()
    for job in queued.json()['items']:
        assert admin_client.get('/api/jobs/' + job['id']).json()['state'] in {'succeeded', 'needs_review'}
    result = admin_client.post('/api/exports', json={'format': 'xlsx', 'filters': {'include_drafts': True}, 'save_local': True})
    assert result.status_code == 201, result.text
    data = result.json()
    assert data['row_count'] == 2
    path = Path(data['saved_path'])
    assert path.parent == tmp_path / 'exports'
    assert re.fullmatch(r'noi-dung-san-pham-\d{8}-\d{6}\.xlsx', path.name)
    downloaded = admin_client.get(data['download_url'])
    assert downloaded.status_code == 200 and path.read_bytes() == downloaded.content
    book = load_workbook(BytesIO(downloaded.content))
    rows = list(book.active.values)
    assert len(rows) == 3
    for row in rows[1:]:
        record = dict(zip(rows[0], row))
        assert record['title'] and record['description'] and record['tags']
        assert record['language'] == 'en-US' and record['status'] in {'draft', 'needs_review'}
    book.close()
    with closing(connect(settings)) as conn:
        assert conn.execute('SELECT count(*) FROM api_attempts').fetchone()[0] == 2


def test_key_daily_status_and_worker_resumes_after_reset(admin_client, settings, fake_clock, app, tiny_png):
    settings.APP_RPD = 1
    products = admin_client.post('/api/products', files=[('files', ('image.png', tiny_png, 'image/png')) for _ in range(2)]).json()['items']
    admin_client.post('/api/jobs', json={'product_ids': [p['id'] for p in products], 'idempotency_key': 'daily-wait'})
    worker = Worker(settings=settings, clock=fake_clock, pool=app.state.key_pool)
    assert worker.run_once()
    fake_clock.advance(5)
    worker.run_once()
    keys = admin_client.get('/api/keys').json()
    assert keys['all_daily_exhausted'] and keys['keys'][0]['daily_exhausted']
    fake_clock.advance(86400)
    assert worker.run_once()
    assert admin_client.get('/api/keys').json()['all_daily_exhausted']  # second daily allowance was consumed
    assert all(p['current_revision'] for p in admin_client.get('/api/products').json()['items'])


def test_key_mutations_need_launch_token(client, app, tmp_path):
    app.state.env_path = tmp_path / '.env'
    for method, path, body in [('POST', '/api/keys/ingest', {'text': 'offline-key-1234567890'}), ('PUT', '/api/keys', {'keys': []}), ('DELETE', '/api/keys/missing', None), ('POST', '/api/keys/missing/reset', {})]:
        response = client.request(method, path, json=body)
        assert response.status_code == 403 and response.json()['error']['code'] == 'csrf_failed'


def test_local_excel_write_failure_is_friendly(admin_client, settings, fake_clock, app, tiny_png, tmp_path, monkeypatch):
    products = admin_client.post('/api/products', files={'files': ('image.png', tiny_png, 'image/png')}).json()['items']
    admin_client.post('/api/jobs', json={'product_ids': [p['id'] for p in products], 'idempotency_key': 'save-failure'})
    assert Worker(settings=settings, clock=fake_clock, pool=app.state.key_pool).run_once()
    blocked = tmp_path / 'blocked'
    blocked.write_text('file instead of directory')
    monkeypatch.setattr(export_service, 'user_dir', lambda: blocked)
    response = admin_client.post('/api/exports', json={'format': 'xlsx', 'filters': {'include_drafts': True}, 'save_local': True})
    assert response.status_code == 500
    assert response.json()['error']['code'] == 'export_save_failed'
    assert 'Kiểm tra quyền ghi' in response.json()['error']['message']
