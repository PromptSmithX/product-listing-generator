"""First-run setup and shell failure handling, without starting a server."""
import getpass
import warnings
from pathlib import Path

import pytest
from dotenv import dotenv_values

from app import launcher
from app.config import ROOT_DIR
from app.routes import admin


@pytest.fixture
def startup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GEMINI_MOCK", "APP_SECRET_KEY", "APP_HOST", "APP_PORT"):
        monkeypatch.delenv(name, raising=False)
    Path(".env.example").write_text("# local config\nGEMINI_API_KEY=\nGEMINI_MOCK=0\nAPP_SECRET_KEY=\nAPP_HOST=127.0.0.1\n", encoding="utf-8")
    secured = []
    def restrict(path):
        secured.append(Path(path))
    monkeypatch.setattr(launcher, "restrict_key_file", restrict)
    monkeypatch.setattr(admin, "restrict_key_file", restrict)
    monkeypatch.setattr(launcher.sys.stdin, "isatty", lambda: True)
    return tmp_path, secured


def test_first_run_interactive_key_is_saved_privately_and_continues(startup, monkeypatch, capsys):
    key = "AIza" + "aB_123-" * 5
    prompts = []
    def paste(prompt):
        prompts.append(prompt)
        return key
    monkeypatch.setattr(launcher.getpass, "getpass", paste)
    assert launcher.prepare() == 0
    assert prompts == ["Dán GEMINI_API_KEY rồi Enter (gõ M để chạy chế độ MOCK thử nghiệm):"]
    values = dotenv_values(".env")
    assert values["GEMINI_API_KEY"] == key and values["GEMINI_MOCK"] == "0"
    assert len(values["APP_SECRET_KEY"]) >= 48
    assert "# local config" in Path(".env").read_text(encoding="utf-8")
    assert not list(Path(".").glob(".env-*.tmp"))
    assert Path(".env") in startup[1] and len(startup[1]) == 3
    output = capsys.readouterr()
    assert key not in output.out + output.err
    assert values["APP_SECRET_KEY"] not in output.out + output.err
    assert not Path(".env").read_bytes().startswith(b"\xef\xbb\xbf")


@pytest.mark.parametrize("choice", ["M", "m", " M "])
def test_first_run_mock_choice_is_persisted(startup, monkeypatch, capsys, choice):
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: choice)
    assert launcher.prepare() == 0
    assert dotenv_values(".env")["GEMINI_MOCK"] == "1"
    assert "MOCK MODE" in capsys.readouterr().out
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: pytest.fail("Already configured mock must not prompt"))
    assert launcher.prepare() == 0


def test_noninteractive_missing_key_continues_without_prompt(startup, monkeypatch):
    monkeypatch.setattr(launcher.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: pytest.fail("No console must not prompt"))
    assert launcher.prepare() == 0
    assert Path(".env").exists() and dotenv_values(".env")["APP_SECRET_KEY"]


def test_existing_key_does_not_prompt(startup, monkeypatch):
    Path(".env").write_text("GEMINI_API_KEY=existing-key\nAPP_SECRET_KEY=existing-secret\n", encoding="utf-8")
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: pytest.fail("Existing key must not prompt"))
    assert launcher.prepare() == 0
    assert dotenv_values(".env")["GEMINI_API_KEY"] == "existing-key"


def test_empty_interactive_input_allows_later_admin_keys(startup, monkeypatch):
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: "  ")
    assert launcher.prepare() == 0
    assert dotenv_values(".env")["GEMINI_API_KEY"] == ""


@pytest.mark.parametrize("bad_key", ["key\nINJECT=1", "key\rINJECT=1", "key\x00"])
def test_interactive_key_rejects_line_injection(startup, monkeypatch, bad_key):
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: bad_key)
    with pytest.raises(ValueError, match="Invalid startup setting"):
        launcher.prepare()
    assert dotenv_values(".env")["GEMINI_API_KEY"] == ""
    assert "INJECT" not in dotenv_values(".env")


def test_getpass_echo_fallback_stops_before_input(startup, monkeypatch, capsys):
    def no_secure_console(prompt):
        warnings.warn("Cannot disable echo", getpass.GetPassWarning)
        pytest.fail("Echoed input fallback must not run")
    monkeypatch.setattr(launcher.getpass, "getpass", no_secure_console)
    monkeypatch.setattr(launcher.sys, "argv", ["launcher", "prepare"])
    assert launcher.main() == 1
    assert "GetPassWarning" in capsys.readouterr().err


def test_interactive_key_write_is_atomic_and_cleans_failed_temporary(startup, monkeypatch):
    Path(".env").write_text("GEMINI_API_KEY=\nAPP_SECRET_KEY=existing-secret\n# preserve\n", encoding="utf-8")
    before = Path(".env").read_bytes()
    monkeypatch.setattr(launcher.getpass, "getpass", lambda prompt: "private-key")
    def cannot_replace(*args):
        raise OSError("replacement denied")
    monkeypatch.setattr(admin.os, "replace", cannot_replace)
    with pytest.raises(OSError):
        launcher.prepare()
    assert Path(".env").read_bytes() == before
    assert not list(Path(".").glob(".env-*.tmp"))


def test_batch_failure_paths_and_server_exit_pause():
    text = (ROOT_DIR / "start.bat").read_text(encoding="utf-8")
    failure = text.split(":fail\n", 1)[1]
    assert "pause\nexit /b 1" in failure
    assert text.count("exit /b 1") == 1
    assert "exit /b %errorlevel%" not in text
    assert "if errorlevel 1 goto fail" in text
    after_server = text.split("-m uvicorn", 1)[1].split(":venv_fail", 1)[0]
    assert "if errorlevel 1 goto fail" in after_server and "pause\nexit /b 0" in after_server
    assert ".requirements.sha256" in text and "hashlib.sha256" in text
    assert text.index("goto install") < text.index(":install") < text.index("-m pip install")
    assert text.index("-m pip install") < text.index(".write_text(")
    for script in ("start.bat", "start.sh"):
        assert not (ROOT_DIR / script).read_bytes().startswith(b"\xef\xbb\xbf")
