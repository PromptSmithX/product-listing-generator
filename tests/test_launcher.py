from pathlib import Path

import pytest
from dotenv import dotenv_values

from app import launcher
from app.config import ROOT_DIR


@pytest.fixture
def startup(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, 'user_dir', lambda: tmp_path)
    monkeypatch.setattr('app.config.user_dir', lambda: tmp_path)
    monkeypatch.setattr('app.startup_logging.user_dir', lambda: tmp_path)
    for name in ('GEMINI_API_KEY', 'GEMINI_API_KEYS', 'GEMINI_MOCK', 'APP_SECRET_KEY', 'APP_HOST', 'APP_PORT'):
        monkeypatch.delenv(name, raising=False)
    sample = tmp_path / 'sample.env'
    sample.write_text('GEMINI_API_KEY=\nGEMINI_MOCK=0\nAPP_SECRET_KEY=\nAPP_HOST=127.0.0.1\n', encoding='utf-8')
    monkeypatch.setattr(launcher, 'resource_path', lambda rel: sample)
    secured = []
    monkeypatch.setattr(launcher, 'restrict_key_file', lambda path: secured.append(path))
    return tmp_path, secured


def test_first_run_without_prompts_or_keys(startup, capsys):
    directory, secured = startup
    assert launcher.prepare() == 0
    path = directory / '.env'
    assert secured == [path]
    assert dotenv_values(path)['GEMINI_API_KEY'] == ''
    assert len(dotenv_values(path)['APP_SECRET_KEY']) >= 48
    assert all((directory / name).is_dir() for name in ('data', 'data/logs', 'exports'))
    assert 'Kéo thả' in capsys.readouterr().out
    before = path.read_bytes()
    assert launcher.prepare() == 0
    assert path.read_bytes() == before


def test_existing_mock_kept(startup, capsys):
    (startup[0] / '.env').write_text('GEMINI_MOCK=1\n', encoding='utf-8')
    assert launcher.prepare() == 0
    assert 'MOCK MODE' in capsys.readouterr().out


def test_prepare_with_cp1252_stdout(startup, monkeypatch):
    import io
    (startup[0] / '.env').write_text('GEMINI_MOCK=1\n', encoding='utf-8')
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding='cp1252')
    monkeypatch.setattr(launcher.sys, 'stdout', stream)
    assert launcher.prepare() == 0
    assert b'MOCK MODE' in buffer.getvalue()


def test_prepare_without_stdout(startup, monkeypatch):
    monkeypatch.setattr(launcher.sys, 'stdout', None)
    assert launcher.prepare() == 0
    text = (startup[0] / 'data/logs/desktop.log').read_text(encoding='utf-8')
    assert 'Đã tạo .env' in text and 'Kéo thả' in text


def test_invalid_host_friendly_error(startup, monkeypatch, capsys):
    (startup[0] / '.env').write_text('APP_HOST=0.0.0.0\n', encoding='utf-8')
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', 'prepare'])
    assert launcher.main() == 1
    assert 'APP_HOST' in capsys.readouterr().err


def test_scripts_launch_desktop_and_keep_dependency_stamp():
    for name in ('start.bat', 'dev.bat', 'start.sh'):
        text = (ROOT_DIR / name).read_text(encoding='utf-8')
        assert '-m app.desktop' in text
        assert '.requirements.sha256' in text and 'hashlib.sha256' in text
        assert 'launcher admin' not in text and 'launcher browser' not in text
        assert '-m uvicorn' not in text and 'GEMINI_MOCK=' not in text
        assert not (ROOT_DIR / name).read_bytes().startswith(b'\xef\xbb\xbf')
    assert '-m app.desktop --dev' in (ROOT_DIR / 'dev.bat').read_text(encoding='utf-8')
    assert 'pause\nexit /b 1' in (ROOT_DIR / 'start.bat').read_text(encoding='utf-8')
