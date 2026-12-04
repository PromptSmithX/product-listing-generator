"""Shared Windows/POSIX startup preparation; no shell evaluation of dotenv values."""
import argparse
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
from app.routes.admin import restrict_key_file


def address(settings: Settings) -> tuple[str, int]:
    if not re.fullmatch(r"[A-Za-z0-9.:-]+", settings.APP_HOST):
        raise ValueError("Invalid bind host")
    return settings.APP_HOST, settings.APP_PORT


def prepare() -> int:
    path = Path(".env")
    if not path.exists():
        shutil.copyfile(".env.example", path)
        restrict_key_file(path)
        print("Created .env. Edit GEMINI_API_KEY (or GEMINI_MOCK=1), host and quotas, then run the launcher again.")
        return 2
    values = dotenv_values(path)
    if not (os.environ.get("APP_SECRET_KEY") or values.get("APP_SECRET_KEY") or "").strip():
        # Replace only the empty setting and never print its generated value.
        text = path.read_text(encoding="utf-8")
        replacement = "APP_SECRET_KEY=" + secrets.token_urlsafe(48)
        updated, count = re.subn(r"(?m)^[ \t]*(?:export[ \t]+)?APP_SECRET_KEY[ \t]*=.*$", replacement, text)
        if not count:
            updated = text.rstrip("\n") + "\n" + replacement + "\n"
        temporary = path.with_name(".env-startup.tmp")
        try:
            temporary.touch(exist_ok=False)
            restrict_key_file(temporary)
            temporary.write_text(updated, encoding="utf-8", newline="\n")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        print("Generated APP_SECRET_KEY in .env. Keep this file private.")
    settings = Settings()
    address(settings)
    if settings.GEMINI_MOCK:
        print("MOCK MODE: offline Gemini, separate mock.sqlite3 database.")
    elif not settings.GEMINI_API_KEY.get_secret_value().strip():
        print("Set GEMINI_API_KEY in .env, or select GEMINI_MOCK=1 for offline use.")
        return 2
    return 0


def ensure_admin(settings: Settings) -> int:
    with closing(connect(settings)) as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE role='admin' AND active=1").fetchone()
    if not exists:
        print("No active administrator. Run python -m app.cli create-admin; starting it now (interactive).", flush=True)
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
    except (ValidationError, ValueError, OSError, EOFError, sqlite3.Error) as exc:
        print(f"Startup stopped ({type(exc).__name__}). Check .env, local permissions and administrator input.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
