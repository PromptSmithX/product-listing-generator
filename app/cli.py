"""Offline operator CLI. Passwords are entered with getpass, never arguments."""
import argparse
import getpass
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from app.auth import create_user, hash_password
from app.clock import SystemClock
from app.config import get_settings
from app.db import backup, migrate, restore, tx_immediate
from app.main import WorkerFileLock
from app.models import Role, utcnow


def read_password() -> str:
    password = getpass.getpass("Password (at least 10 characters): ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        raise ValueError("Passwords do not match")
    if not 10 <= len(password) <= 1024:
        raise ValueError("Password must contain 10 to 1024 characters")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db")
    commands.add_parser("migrate")
    create = commands.add_parser("create-admin")
    create.add_argument("--username")
    reset = commands.add_parser("reset-password")
    reset.add_argument("--username", required=True)
    save = commands.add_parser("backup")
    save.add_argument("--dest", type=Path)
    load = commands.add_parser("restore")
    load.add_argument("--src", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
        clock = SystemClock()
        if args.command in {"init-db", "migrate"}:
            versions = migrate(settings)
            print(f"Database ready; applied migrations: {versions}")
        elif args.command == "create-admin":
            migrate(settings)
            username = args.username or input("Admin username: ")
            create_user(username, read_password(), Role.admin, settings=settings, clock=clock)
            print("Administrator created.")
        elif args.command == "reset-password":
            migrate(settings)
            password = hash_password(read_password())
            with tx_immediate(settings=settings) as conn:
                row = conn.execute("SELECT id FROM users WHERE username=?", (args.username.strip().casefold(),)).fetchone()
                if row is None:
                    raise ValueError("User not found")
                conn.execute("UPDATE users SET password_hash=? WHERE id=?", (password, row["id"]))
                conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (utcnow(clock), row["id"]))
            print("Password reset; existing sessions revoked.")
        elif args.command == "backup":
            if not settings.db_path.is_file():
                raise ValueError("Initialize the database first")
            dest = args.dest or settings.DATA_DIR / "backups" / f"backup-{clock.now_utc():%Y%m%dT%H%M%S%fZ}.sqlite3"
            backup(dest, settings)
            print(f"Database backup written: {dest}")
        elif args.command == "restore":
            lock = WorkerFileLock(settings.DATA_DIR / "worker.lock")
            if not lock.acquire():
                raise ValueError("Stop the application worker before restoring")
            try:
                restore(args.src, settings)
            finally:
                lock.release()
            print("Database restored. Image storage must be restored separately.")
        return 0
    except ValidationError:
        print("Invalid configuration. Check required settings and quota limits.", file=sys.stderr)
    except (ValueError, sqlite3.Error, OSError) as exc:
        # These local operator errors never include API request/secret material.
        print(f"Command failed ({type(exc).__name__}). Check arguments and local database.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
