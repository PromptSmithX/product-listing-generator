"""Bootstrap private local configuration without console prompts or a browser."""
import argparse
import shutil
import sqlite3
import sys

from pydantic import ValidationError

from app.config import Settings
from app.paths import resource_path, user_dir
from app.routes.admin import restrict_key_file


def address(settings: Settings) -> tuple[str, int]:
    return Settings.validate_host(settings.APP_HOST), settings.APP_PORT


def prepare() -> int:
    path = user_dir() / ".env"
    if not path.exists():
        shutil.copyfile(resource_path(".env.example"), path)
        restrict_key_file(path)
        print("Đã tạo .env từ cấu hình mẫu.")
    settings = Settings()
    address(settings)
    if settings.GEMINI_MOCK:
        print("MOCK MODE: Gemini thử nghiệm offline, dùng database mock.sqlite3 riêng.")
    elif not settings.api_keys():
        print("Kéo thả file .txt chứa API key vào cửa sổ để bắt đầu.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "address"))
    command = parser.parse_args().command
    try:
        if command == "prepare":
            return prepare()
        print(*address(Settings()))
        return 0
    except (ValidationError, ValueError, OSError, sqlite3.Error) as exc:
        if isinstance(exc, ValidationError) and any(error["loc"] == () for error in exc.errors()):
            print("APP_HOST phải là địa chỉ loopback; kiểm tra giới hạn quota trong .env.", file=sys.stderr)
        else:
            print(f"Khởi động dừng ({type(exc).__name__}). Kiểm tra .env và quyền ghi file.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
