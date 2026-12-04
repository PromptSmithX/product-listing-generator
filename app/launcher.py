"""Shared Windows/POSIX startup preparation; no shell evaluation of dotenv values."""
import argparse
import getpass
import os
import re
import secrets
import shutil
import sqlite3
import sys
import time
import urllib.request
import webbrowser
from contextlib import closing
from pathlib import Path

from dotenv import dotenv_values
from pydantic import ValidationError

from app.cli import main as cli
from app.config import Settings
from app.db import connect
from app.routes.admin import atomic_env_setting, restrict_key_file


def address(settings: Settings) -> tuple[str, int]:
    if not re.fullmatch(r"[A-Za-z0-9.:-]+", settings.APP_HOST):
        raise ValueError("Invalid bind host")
    return settings.APP_HOST, settings.APP_PORT


def prepare() -> int:
    path = Path(".env")
    if not path.exists():
        shutil.copyfile(".env.example", path)
        restrict_key_file(path)
        print("Đã tạo .env từ cấu hình mẫu. Kiểm tra host và quota trong file này.")
    values = dotenv_values(path)
    if not (os.environ.get("APP_SECRET_KEY") or values.get("APP_SECRET_KEY") or "").strip():
        atomic_env_setting(path, "APP_SECRET_KEY", secrets.token_urlsafe(48))
        print("Đã tạo APP_SECRET_KEY trong .env. Giữ file này riêng tư.")
    settings = Settings()
    address(settings)
    if not settings.GEMINI_MOCK and not settings.GEMINI_API_KEY.get_secret_value().strip() and sys.stdin.isatty():
        # getpass must never fall back to an echoed console read.
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass("Dán GEMINI_API_KEY rồi Enter (gõ M để chạy chế độ MOCK thử nghiệm):").strip()
        if value.upper() == "M":
            atomic_env_setting(path, "GEMINI_MOCK", "1")
            settings = Settings(GEMINI_MOCK=True)
        elif value:
            atomic_env_setting(path, "GEMINI_API_KEY", value)
            settings = Settings(GEMINI_API_KEY=value)
    if settings.GEMINI_MOCK:
        print("MOCK MODE: Gemini thử nghiệm offline, dùng database mock.sqlite3 riêng.")
    elif not settings.GEMINI_API_KEY.get_secret_value().strip():
        print("Chưa có GEMINI_API_KEY. Điền key trong .env hoặc chọn GEMINI_MOCK=1 để thử offline.")
        return 2
    return 0


def ensure_admin(settings: Settings) -> int:
    with closing(connect(settings)) as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE role='admin' AND active=1").fetchone()
    if not exists:
        print("Chưa có quản trị viên hoạt động. Đang mở bước tạo tài khoản admin (tương tác).", flush=True)
        return cli(["create-admin"])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "admin", "address", "browser"))
    command = parser.parse_args().command
    try:
        if command == "prepare":
            return prepare()
        settings = Settings()
        if command == "admin":
            return ensure_admin(settings)
        host, port = address(settings)
        if command == "address":
            print(host, port)
        else:
            host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
            url = f"http://{'[' + host + ']' if ':' in host else host}:{port}/"
            for _ in range(30):
                try:
                    with urllib.request.urlopen(url + "login", timeout=1):
                        webbrowser.open(url)
                    break
                except OSError:
                    time.sleep(0.5)
        return 0
    except (ValidationError, ValueError, OSError, EOFError, sqlite3.Error, getpass.GetPassWarning) as exc:
        print(f"Khởi động dừng ({type(exc).__name__}). Kiểm tra .env, quyền ghi file và thông tin admin.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
