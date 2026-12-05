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
            assert client.post('/api/keys/missing/reset', json={}).status_code == 403
            assert client.post('/api/keys/missing/reset', json={}, headers={'X-CSRF-Token': me['csrf_token']}).status_code == 404
            assert 'data-desktop="true"' in client.get('/').text
            assert not client.cookies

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


@pytest.mark.parametrize('stage', ['create', 'start'])
def test_window_failure_keeps_server_until_fallback_dialog_closed(settings, monkeypatch, caplog, stage):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, 'open', opened.append)

    def fail(*args, **kwargs):
        raise RuntimeError('Window failed')

    def dialog(message):
        assert 'Đang chạy' in message and desktop.IT_HELP in message
        assert 'Window failed' in caplog.text
        with httpx.Client(base_url=opened[0], trust_env=False) as client:
            assert client.get('/api/health').json()['worker_running']

    monkeypatch.setattr(desktop, 'show_message', dialog)
    gui = SimpleNamespace(create_window=fail if stage == 'create' else lambda *a, **k: SimpleNamespace(), start=fail)
    assert desktop.run_desktop(settings, webview_module=gui) == 0
    assert not any(t.name in {'desktop-server', 'listing-worker'} for t in threading.enumerate())
    lock = WorkerFileLock(settings.DATA_DIR / 'worker.lock')
    assert lock.acquire()
    lock.release()


@pytest.mark.parametrize('missing_streams', [False, True])
def test_main_safe_output_and_file_logging(settings, tmp_path, monkeypatch, missing_streams):
    import io
    import logging
    import sys
    from app.startup_logging import safe_print

    monkeypatch.setattr('app.startup_logging.user_dir', lambda: tmp_path)
    buffers = [io.BytesIO(), io.BytesIO()]
    streams = [io.TextIOWrapper(buffer, encoding='cp1252') for buffer in buffers]
    monkeypatch.setattr(sys, 'stdout', None if missing_streams else streams[0])
    monkeypatch.setattr(sys, 'stderr', None if missing_streams else streams[1])
    monkeypatch.setattr(desktop, 'prepare', lambda: safe_print('Đã chuẩn bị cấu hình.'))
    monkeypatch.setattr(desktop, 'Settings', lambda: settings)

    def run(*args, **kwargs):
        assert sys.stdout.encoding == 'utf-8' and sys.stderr.encoding == 'utf-8'
        assert sys.stdout.errors == 'replace' and sys.stderr.errors == 'replace'
        print('Cửa sổ đã mở', flush=True)
        logging.getLogger('desktop-test').debug('Debug tiếng Việt')
        return 0

    monkeypatch.setattr(desktop, 'run_desktop', run)
    assert desktop.main(['--dev']) == 0
    text = (tmp_path / 'data/logs/desktop.log').read_text(encoding='utf-8')
    assert 'Debug tiếng Việt' in text
    if missing_streams:
        assert 'Đã chuẩn bị' in text and 'Cửa sổ đã mở' in text
        assert sys.stdout is None and sys.stderr is None
    else:
        assert 'Cửa sổ đã mở' in buffers[0].getvalue().decode('utf-8')


def test_main_records_sanitized_exception_before_message(settings, tmp_path, monkeypatch, caplog):
    from pydantic import SecretStr
    monkeypatch.setattr('app.startup_logging.user_dir', lambda: tmp_path)
    monkeypatch.setattr(desktop, 'prepare', lambda: 0)
    monkeypatch.setattr(desktop, 'Settings', lambda: settings)
    key = 'AIza' + 'private-key-placeholder' * 2
    settings.GEMINI_API_KEY = SecretStr(key)
    secret = settings.APP_SECRET_KEY.get_secret_value()

    def fail(*args, **kwargs):
        raise RuntimeError(f'WebView initialization failed: {key} {secret} Bearer private-token')

    monkeypatch.setattr(desktop, 'run_desktop', fail)
    messages = []

    def message(text):
        # FileHandler flushes each record, so the diagnostic precedes the dialog.
        log = (tmp_path / 'data/logs/desktop.log').read_text(encoding='utf-8')
        assert 'RuntimeError: WebView initialization failed' in log
        assert 'test_desktop.py:' in log and '(fail)' in log
        assert all(value not in log for value in (key, secret, 'private-token'))
        assert all(value not in caplog.text for value in (key, secret, 'private-token'))
        messages.append(text)

    monkeypatch.setattr(desktop, 'show_message', message)
    assert desktop.main([]) == 1
    assert messages


def test_main_validation_diagnostics_omit_settings_input(tmp_path, monkeypatch):
    from app.config import Settings
    monkeypatch.setattr('app.startup_logging.user_dir', lambda: tmp_path)

    def prepare():
        Settings(_env_file=None, APP_HOST='0.0.0.0', GEMINI_API_KEY='opaque-private-input')

    monkeypatch.setattr(desktop, 'prepare', prepare)
    monkeypatch.setattr(desktop, 'show_message', lambda text: None)
    assert desktop.main([]) == 1
    text = (tmp_path / 'data/logs/desktop.log').read_text(encoding='utf-8')
    assert 'ValidationError' in text and 'APP_HOST' in text
    assert 'opaque-private-input' not in text and 'input_value' not in text
