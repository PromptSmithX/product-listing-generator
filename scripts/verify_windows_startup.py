"""Verify start/dev scripts in an isolated install; mock only the native window."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent


def main():
    if os.name != "nt":
        print("Windows-only startup verification")
        return 0
    artifacts = ROOT / ".pytest_cache/t9-artifacts"
    target = artifacts / ("startup space " + uuid4().hex[:8])
    target.mkdir(parents=True)
    for name in ("app", "prompts"):
        shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("start.bat", "dev.bat", "requirements.txt"):
        shutil.copy2(ROOT / name, target / name)
    sample = (ROOT / ".env.example").read_text(encoding="utf-8").replace("GEMINI_MOCK=0", "GEMINI_MOCK=1")
    (target / ".env.example").write_text(sample, encoding="utf-8")
    shutil.copy2(target / "app/desktop.py", target / "app/desktop_runtime.py")
    # Run the real entrypoint/server/lifespan. A fake webview returns immediately.
    wrapper = """from types import SimpleNamespace
from app import desktop_runtime as runtime

class Closed:
    def __iadd__(self, callback):
        return self

class View:
    def create_window(self, title, url, **kwargs):
        print('MOCK_WINDOW', title, kwargs['width'], kwargs['height'], flush=True)
        return SimpleNamespace(events=SimpleNamespace(closed=Closed()))
    def start(self, **kwargs):
        print('MOCK_WEBVIEW_DEBUG', kwargs['debug'], flush=True)

original = runtime.run_desktop
def run(settings, **kwargs):
    return original(settings, webview_module=View(), **kwargs)
runtime.run_desktop = run
runtime.show_message = lambda text: print(text, flush=True)
raise SystemExit(runtime.main())
"""
    (target / "app/desktop.py").write_text(wrapper, encoding="utf-8")
    junction = target / ".venv"
    result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(junction), str(ROOT / ".venv")], capture_output=True, text=True)
    assert result.returncode == 0, "Could not create isolated venv junction"
    stamp = ROOT / ".venv/.requirements.sha256"
    old_stamp = stamp.read_bytes() if stamp.exists() else None
    env = {k: v for k, v in os.environ.items() if k not in {"APP_SECRET_KEY", "GEMINI_MOCK", "DATA_DIR", "GEMINI_API_KEY", "GEMINI_API_KEYS", "APP_HOST", "APP_PORT"}}
    env.update(PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONUTF8="1", RUN_LIVE_GEMINI="0")
    logs = []
    try:
        for index, (script, expected, overrides) in enumerate((("start.bat", 0, {}), ("dev.bat", 0, {}), ("start.bat", 1, {"APP_HOST": "0.0.0.0"}))):
            result = subprocess.run(["cmd", "/d", "/c", str(target / script)], cwd=artifacts, env={**env, **overrides}, input="", capture_output=True, text=True, encoding="utf-8", timeout=90)
            logs.append(result.stdout + result.stderr)
            assert result.returncode == expected, logs[-1]
            assert "Traceback" not in logs[-1]
            if index == 0:
                assert (target / ".env").exists() and "Đã tạo .env" in logs[-1]
                assert "MOCK_WINDOW Product Listing Generator 1400 900" in logs[-1]
            elif index == 1:
                assert "bỏ qua cài đặt" in logs[-1]
                assert "MOCK_WEBVIEW_DEBUG True" in logs[-1]
            else:
                assert "loopback" in logs[-1] and "Khởi động thất bại" in logs[-1]
        assert (target / "data/mock.sqlite3").is_file()
        (artifacts / "start-bat.log").write_text("\n".join(logs), encoding="utf-8")
        evidence = {"passed": True, "installation": str(target), "cases": 3, "mocked_native_window": True, "different_cwd_and_spaces": True, "dev_mode": True, "non_loopback_rejected": True}
        (artifacts / "start-bat.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        print(json.dumps(evidence))
    finally:
        if old_stamp is None:
            stamp.unlink(missing_ok=True)
        else:
            stamp.write_bytes(old_stamp)
        # Remove only the junction, never traverse the shared venv target.
        os.rmdir(junction)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
