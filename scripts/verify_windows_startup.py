"""Verify start.bat in an isolated install through interactive admin creation.

No live .env is touched; an existing venv junction keeps this check offline.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


def main():
    if os.name != "nt":
        print("Windows-only startup verification")
        return 0
    artifacts = ROOT / ".pytest_cache/t5-artifacts"
    target = artifacts / ("startup space " + uuid4().hex[:8])
    target.mkdir(parents=True)
    for name in ("app", "prompts"):
        shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("start.bat", ".env.example", "requirements.txt"):
        shutil.copy2(ROOT / name, target / name)
    result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(target / ".venv"), str(ROOT / ".venv")], capture_output=True, text=True)
    assert result.returncode == 0, "Could not create isolated venv junction"
    env = {key: value for key, value in os.environ.items() if key not in {"APP_SECRET_KEY", "GEMINI_MOCK", "DATA_DIR", "GEMINI_API_KEY", "APP_HOST", "APP_PORT"}}
    env.update(PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONUTF8="1")
    command = ["cmd", "/d", "/c", str(target / "start.bat")]
    first = subprocess.run(command, cwd=artifacts, env=env, input="", capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert first.returncode == 1
    assert (target / ".env").exists() and "Đã tạo .env" in first.stdout
    assert "Đã tạo APP_SECRET_KEY" in first.stdout
    assert "Khởi động thất bại" in first.stdout
    text = (target / ".env").read_text(encoding="utf-8").replace("GEMINI_MOCK=0", "GEMINI_MOCK=1")
    (target / ".env").write_text(text, encoding="utf-8")
    second = subprocess.run(command, cwd=artifacts, env=env, input="", capture_output=True, text=True, encoding="utf-8", timeout=60)
    (artifacts / "start-bat.log").write_text(first.stdout + first.stderr + second.stdout + second.stderr, encoding="utf-8")
    assert "bỏ qua cài đặt" in second.stdout
    assert "Chưa có quản trị viên hoạt động" in second.stdout and "Admin username:" in second.stdout
    assert (target / "data/mock.sqlite3").exists()
    secret = dotenv_values(target / ".env")["APP_SECRET_KEY"]
    assert len(secret) >= 48 and secret not in first.stdout + first.stderr + second.stdout + second.stderr
    assert "Traceback" not in first.stderr + second.stderr
    # Verify the actual cmd.exe FOR /F parser also reads the dotenv bind address.
    check = target / "check-address.bat"
    check.write_text('@echo off\ncd /d "%~dp0"\nfor /f "tokens=1,2" %%A in (\'".venv\\Scripts\\python.exe" -m app.launcher address\') do (\nset "APP_HOST=%%A"\nset "APP_PORT=%%B"\n)\necho %APP_HOST% %APP_PORT%\n', encoding="utf-8")
    address = subprocess.run(["cmd", "/d", "/c", str(check)], cwd=artifacts, env=env, capture_output=True, text=True, timeout=20)
    assert address.returncode == 0 and "127.0.0.1 8765" in address.stdout, address.stdout + address.stderr
    evidence = {"passed": True, "installation": str(target), "missing_env_created": True, "secret_generated_privately": True, "migrated_mock_db": True,
                "interactive_admin_prompt_reached": True, "address_from_dotenv": "127.0.0.1 8765", "different_cwd_and_spaces": True,
                "note": "Admin input intentionally EOF; startup exits before Uvicorn, no real environment touched"}
    (artifacts / "start-bat.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
