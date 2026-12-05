from contextlib import closing
import socket
import threading
from types import SimpleNamespace

import httpx
import pytest

from app import desktop
from app.main import WorkerFileLock


class ClosedEvent:
    def __iadd__(self, callback):
        self.callback = callback
        return self


@pytest.mark.parametrize('dev', [False, True])
def test_desktop_real_server_start_close_and_release(settings, dev):
    closed = ClosedEvent()
    seen = {}

    def create_window(title, url, **options):
        seen.update(title=title, url=url, **options)
        return SimpleNamespace(events=SimpleNamespace(closed=closed))

    def start(**options):
        seen['start'] = options
        with httpx.Client(base_url=seen['url'], trust_env=False) as client:
            assert client.get('/api/health').json() == {'ok': True, 'worker_running': True}
            assert client.get('/').status_code == 200
            me = client.get('/api/auth/me').json()
            assert me['user']['username'] == 'local'
            assert client.post('/api/admin/queue/pause', json={}).status_code == 403
            assert client.post('/api/admin/queue/pause', json={}, headers={'X-CSRF-Token': me['csrf_token']}).status_code == 200
            assert not client.cookies
        closed.callback()

    with closing(socket.socket()) as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    gui = SimpleNamespace(create_window=create_window, start=start)
    assert desktop.run_desktop(settings, dev=dev, port=port, webview_module=gui) == 0
    assert seen['url'] == f'http://127.0.0.1:{port}'
    assert seen['title'] == 'Product Listing Generator'
    assert seen['width'] == 1400 and seen['height'] == 900
    assert seen['start']['debug'] is dev
    assert not any(t.name in {'desktop-server', 'listing-worker'} for t in threading.enumerate())
    lock = WorkerFileLock(settings.DATA_DIR / 'worker.lock')
    assert lock.acquire()
    lock.release()
    with closing(socket.socket()) as sock:
        assert sock.connect_ex(('127.0.0.1', port)) != 0


def test_second_instance_friendly_message(settings, monkeypatch):
    messages = []
    monkeypatch.setattr(desktop, 'show_message', messages.append)
    lock = WorkerFileLock(settings.DATA_DIR / 'worker.lock')
    assert lock.acquire()
    try:
        assert desktop.run_desktop(settings, webview_module=SimpleNamespace()) == 1
    finally:
        lock.release()
    assert 'đang chạy' in messages[0]


def test_window_failure_stops_server_and_worker(settings):
    def fail(*args, **kwargs):
        raise RuntimeError('Window failed')

    with pytest.raises(RuntimeError, match='Window failed'):
        desktop.run_desktop(settings, webview_module=SimpleNamespace(create_window=fail))
    assert not any(t.name in {'desktop-server', 'listing-worker'} for t in threading.enumerate())
    lock = WorkerFileLock(settings.DATA_DIR / 'worker.lock')
    assert lock.acquire()
    lock.release()
