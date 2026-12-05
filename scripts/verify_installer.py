"""Offline acceptance of the real Setup.exe and installed windowed application.

Run with build venv Python on Windows. Only the fresh installed .env is read;
the installed child has Windows-only PATH and no Python/venv environment.
Evidence and the preserved installation stay under %TEMP% and .pytest_cache.
"""
import ctypes
from ctypes import wintypes
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import tempfile
import time

import httpx
from dotenv import dotenv_values
from PIL import Image
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import __version__
from app.services.env_file import atomic_env_setting

user32 = ctypes.WinDLL('user32', use_last_error=True)
callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


def text(hwnd):
    buffer = ctypes.create_unicode_buffer(8192)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def native_window(hwnd):
    buffer = ctypes.create_unicode_buffer(512)
    user32.GetClassNameW(hwnd, buffer, len(buffer))
    return text(hwnd) == 'Product Listing Generator' and buffer.value.startswith('WindowsForms10.Window')


def windows(pid):
    found = []
    @callback_type
    def visit(hwnd, param):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            found.append(hwnd)
        return True
    user32.EnumWindows(visit, 0)
    return found


def children_text(hwnd):
    found = []
    @callback_type
    def visit(child, param):
        found.append(text(child))
        return True
    user32.EnumChildWindows(hwnd, visit, 0)
    return '\n'.join(found)


def wait_dialog(process, expected):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        for hwnd in windows(process.pid):
            message = children_text(hwnd)
            if expected in message:
                return hwnd, message
        assert process.poll() is None, 'App exited before expected dialog'
        time.sleep(.1)
    raise AssertionError('Expected installed app dialog did not appear')


def stop(process):
    if process is None or process.poll() is not None:
        return
    deadline = time.monotonic() + 35
    while process.poll() is None and time.monotonic() < deadline:
        # Health can become ready before the GUI exists. Retry as it initializes.
        for hwnd in windows(process.pid):
            if text(hwnd) == 'Product Listing Generator':
                user32.PostMessageW(hwnd, 0x10, 0, 0)  # WM_CLOSE
        time.sleep(.2)
    if process.poll() is None:
        process.kill()
        process.wait(timeout=10)
        raise AssertionError('GUI did not shut down gracefully')


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_health(process, client):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert process.poll() is None, 'Installed app stopped during startup'
        try:
            if client.get('/api/health').json() == {'ok': True, 'worker_running': True}:
                return
        except (httpx.TransportError, ValueError):
            pass
        time.sleep(.15)
    raise AssertionError('Installed app readiness timed out')


def ok(response, code=200):
    assert response.status_code == code, f'HTTP {response.status_code} at {response.request.url.path}'
    return response.json()


def main():
    setup = ROOT / f'dist/ProductListingGenerator-Setup-{__version__}.exe'
    evidence = ROOT / '.pytest_cache/t11-artifacts'
    evidence.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='PLG-T11-'))
    target = work / 'Staff App'
    exe = target / 'ProductListingGenerator.exe'
    # Remove all app configuration overrides, as well as Python/venv discovery.
    public_names = set(dotenv_values(ROOT / '.env.example'))
    env = {k: v for k, v in os.environ.items() if k not in public_names and k not in
           {'VIRTUAL_ENV', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'}}
    env['PATH'] = os.pathsep.join([str(Path(os.environ['SystemRoot']) / 'System32'), os.environ['SystemRoot']])
    env['RUN_LIVE_GEMINI'] = '0'
    assert all(shutil.which(name, path=env['PATH']) is None for name in ('python.exe', 'pythonw.exe', 'py.exe'))
    process = second = None
    disabled_dll = None
    result = {'passed': False, 'installer': str(setup), 'setup_bytes': setup.stat().st_size,
              'installation': str(target), 'child_path': env['PATH'], 'no_python_on_path': True}
    def install(label):
        subprocess.run([str(setup), '/VERYSILENT', '/CURRENTUSER', '/SUPPRESSMSGBOXES', '/NORESTART',
                        '/SP-', '/DIR=' + str(target), '/LOG=' + str(evidence / f'{label}.log')],
                       env=env, cwd=work, check=True, timeout=180)
        assert exe.is_file()
    def launch(selected_port):
        return subprocess.Popen([str(exe), '--port', str(selected_port)], cwd=work, env=env)
    try:
        install('install')
        assert not (target / '.env').exists()
        # The very first launch has zero keys and real mode; it must still open UI.
        selected = port()
        process = launch(selected)
        with httpx.Client(base_url=f'http://127.0.0.1:{selected}', trust_env=False, timeout=15) as client:
            wait_health(process, client)
            assert client.get('/').status_code == 200
            assert ok(client.get('/api/keys'))['keys'] == []
            values = dotenv_values(target / '.env')
            assert len(values['APP_SECRET_KEY']) >= 48
            assert values['GEMINI_MOCK'] == '0'
            assert all((target / name).is_dir() for name in ('data/logs', 'exports'))
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline and not any(native_window(w) for w in windows(process.pid)):
                time.sleep(.1)
            assert any(native_window(w) for w in windows(process.pid)), 'Native window missing'
            # Let native WebView2 finish its asynchronous first initialization.
            time.sleep(2)
        result.update(first_launch_zero_keys=True, env_created=True, secret_persisted=True, native_window=True)
        stop(process)
        process = None
        # Only the installed configuration is changed to mock.
        atomic_env_setting(target / '.env', 'GEMINI_MOCK', '1')
        selected = port()
        process = launch(selected)
        with httpx.Client(base_url=f'http://127.0.0.1:{selected}', trust_env=False, timeout=15) as client:
            wait_health(process, client)
            token = ok(client.get('/api/auth/me'))['csrf_token']
            assert client.post('/api/keys/ingest', json={'text': 'offline-installer-key-1234567890'}).status_code == 403
            client.headers['X-CSRF-Token'] = token
            assert ok(client.post('/api/keys/ingest', json={'text': 'offline-installer-key-1234567890'}))['added'] == 1
            png = BytesIO()
            Image.new('RGB', (40, 40), (30, 120, 190)).save(png, 'PNG')
            products = ok(client.post('/api/products', data={'product_type': 'Mug'}, files=[
                ('files', ('front.png', png.getvalue(), 'image/png')),
                ('files', ('back.png', png.getvalue(), 'image/png'))]), 201)['items']
            assert len(products) == 2
            jobs = ok(client.post('/api/jobs', json={'product_ids': [p['id'] for p in products], 'idempotency_key': 'installer-offline'}), 202)['items']
            deadline = time.monotonic() + 60
            for job in jobs:
                while time.monotonic() < deadline:
                    state = ok(client.get('/api/jobs/' + job['id']))['state']
                    if state in {'succeeded', 'needs_review'}:
                        break
                    assert state not in {'failed', 'canceled', 'interrupted'}, state
                    time.sleep(.2)
                else:
                    raise AssertionError('Mock job timed out')
            export = ok(client.post('/api/exports', json={'format': 'xlsx', 'filters': {'include_drafts': True}, 'save_local': True}), 201)
            saved = Path(export['saved_path'])
            assert saved.parent == target / 'exports'
            book = load_workbook(saved)
            rows = list(book.active.values)
            book.close()
            assert len(rows) == 3
            for row in rows[1:]:
                record = dict(zip(rows[0], row))
                assert all(record[name] for name in ('title', 'description', 'tags'))
            # A real second frozen process must show the friendly duplicate message.
            second = launch(port())
            hwnd, message = wait_dialog(second, 'Ứng dụng đang chạy')
            stop(second)
            assert second.returncode == 1
            assert client.get('/api/health').status_code == 200
        result.update(health=True, launch_token_ingest=True, products=2, jobs=2, xlsx_rows=2,
                      saved_path=str(saved), second_launch_friendly=True)
        stop(process)
        process = None
        env_before = (target / '.env').read_bytes()
        # Upgrade in place preserves private configuration and all data.
        install('upgrade')
        assert (target / '.env').read_bytes() == env_before and saved.is_file()
        result['upgrade_preserved_keys'] = True
        subprocess.run([str(target / 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                        '/LOG=' + str(evidence / 'uninstall.log')], cwd=work, env=env, check=True, timeout=120)
        deadline = time.monotonic() + 30
        while exe.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        assert not exe.exists()
        assert (target / '.env').read_bytes() == env_before
        assert (target / 'data/mock.sqlite3').is_file() and saved.is_file()
        result['silent_uninstall_kept_data'] = True
        install('reinstall')
        assert (target / '.env').read_bytes() == env_before
        selected = port()
        process = launch(selected)
        with httpx.Client(base_url=f'http://127.0.0.1:{selected}', trust_env=False, timeout=15) as client:
            wait_health(process, client)
            keys = ok(client.get('/api/keys'))['keys']
            assert len(keys) == 1
            assert len(ok(client.get('/api/products'))['items']) == 2
        result['reinstall_kept_keys_and_products'] = True
        stop(process)
        process = None
        # Exercise a real frozen Python.NET failure; the app must keep HTTP alive
        # behind its Vietnamese fallback dialog, then shut down on dialog close.
        dll = target / '_internal/pythonnet/runtime/Python.Runtime.dll'
        disabled_dll = dll.with_suffix('.disabled')
        dll.rename(disabled_dll)
        selected = port()
        process = launch(selected)
        with httpx.Client(base_url=f'http://127.0.0.1:{selected}', trust_env=False, timeout=15) as client:
            wait_health(process, client)
            hwnd, message = wait_dialog(process, 'Đang chạy – bấm OK để thoát')
            assert 'Gửi file data\\logs\\desktop.log cho IT' in message
            assert client.get('/api/health').json()['worker_running']
        stop(process)
        assert process.returncode == 0
        process = None
        log = (target / 'data/logs/desktop.log').read_text(encoding='utf-8')
        assert 'Desktop webview failed:' in log
        assert 'offline-installer-key-1234567890' not in log
        assert values['APP_SECRET_KEY'] not in log
        disabled_dll.rename(dll)
        disabled_dll = None
        result['frozen_pythonnet_browser_fallback'] = True
        result['passed'] = True
    finally:
        try:
            stop(second)
            stop(process)
        finally:
            if disabled_dll is not None and disabled_dll.exists():
                disabled_dll.rename(disabled_dll.with_suffix('.dll'))
            (evidence / 'installed-smoke.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
