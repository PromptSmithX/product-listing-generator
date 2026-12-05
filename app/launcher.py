"""Bootstrap private local configuration without console prompts or a browser."""
import argparse
import secrets
import shutil
import sqlite3
import sys

from pydantic import ValidationError
from dotenv import dotenv_values

from app.config import Settings
from app.paths import resource_path, user_dir
from app.services.env_file import atomic_env_setting, restrict_key_file
from app.startup_logging import safe_print


def address(settings: Settings) -> tuple[str, int]:
    return Settings.validate_host(settings.APP_HOST), settings.APP_PORT


def prepare() -> int:
    path = user_dir() / ".env"
    if not path.exists():
        shutil.copyfile(resource_path(".env.example"), path)
        restrict_key_file(path)
        safe_print("Đã tạo .env từ cấu hình mẫu.")
    if not (dotenv_values(path).get("APP_SECRET_KEY") or "").strip():
        atomic_env_setting(path, "APP_SECRET_KEY", secrets.token_urlsafe(48))
    settings = Settings()
    address(settings)
    for directory in (settings.DATA_DIR, settings.DATA_DIR / "logs", user_dir() / "exports"):
        directory.mkdir(parents=True, exist_ok=True)
    if settings.GEMINI_MOCK:
        safe_print("MOCK MODE: Gemini thử nghiệm offline, dùng database mock.sqlite3 riêng.")
    elif not settings.api_keys():
        safe_print("Kéo thả file .txt chứa API key vào cửa sổ để bắt đầu.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "address"))
    command = parser.parse_args().command
    try:
        if command == "prepare":
            return prepare()
        host, port = address(Settings())
        safe_print(f"{host} {port}")
        return 0
    except (ValidationError, ValueError, OSError, sqlite3.Error) as exc:
        if isinstance(exc, ValidationError) and any(error["loc"] == () for error in exc.errors()):
            safe_print("APP_HOST phải là địa chỉ loopback; kiểm tra giới hạn quota trong .env.", error=True)
        else:
            safe_print(f"Khởi động dừng ({type(exc).__name__}). Kiểm tra .env và quyền ghi file.", error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
