"""Offline database and backup commands for the local application."""
import argparse
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from app.clock import SystemClock
from app.config import get_settings
from app.db import migrate
from app.main import WorkerFileLock
from app.services.storage import backup_bundle, restore_bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db")
    commands.add_parser("migrate")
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
        elif args.command == "backup":
            if not settings.db_path.is_file():
                raise ValueError("Initialize the database first")
            dest = args.dest or settings.DATA_DIR / "backups" / f"backup-{clock.now_utc():%Y%m%dT%H%M%S%fZ}"
            lock = WorkerFileLock(settings.DATA_DIR / "worker.lock")
            if not lock.acquire():
                raise ValueError("Stop the application before backing up")
            try:
                backup_bundle(dest, settings)
            finally:
                lock.release()
            print(f"Database, images and exports backup written: {dest}")
        elif args.command == "restore":
            lock = WorkerFileLock(settings.DATA_DIR / "worker.lock")
            if not lock.acquire():
                raise ValueError("Stop the application worker before restoring")
            try:
                restore_bundle(args.src, settings)
            finally:
                lock.release()
            print("Database, images and exports restored.")
        return 0
    except ValidationError:
        print("Invalid configuration. Check required settings and quota limits.", file=sys.stderr)
    except (ValueError, sqlite3.Error, OSError) as exc:
        # These local operator errors never include API request/secret material.
        print(f"Command failed ({type(exc).__name__}). Check arguments and local database.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
