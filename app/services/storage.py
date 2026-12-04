"""Offline backup bundles: SQLite snapshot plus private image/export storage.

Callers must hold WorkerFileLock and stop the HTTP application before calling.
Bundles are directories, not archives; no untrusted archive paths are extracted.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from app.config import Settings
from app.db import backup, restore


def _native(path: Path) -> Path:
    """copytree's Windows copy API needs extended paths beyond MAX_PATH."""
    absolute = str(path.resolve())
    if os.name == "nt" and not absolute.startswith("\\\\?\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:] if absolute.startswith("\\\\") else "\\\\?\\" + absolute)
    return Path(absolute)


def _hashes(root: Path) -> dict[str, str]:
    if root.is_symlink() or root.is_junction():
        raise ValueError("Linked backup directories are unsupported")
    root = _native(root)
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction() or (path.exists() and not path.resolve().is_relative_to(root.resolve())):
            raise ValueError("Linked backup files are unsupported")
        if path.is_file() and path != root / "manifest.json":
            with path.open("rb") as handle:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(handle, "sha256").hexdigest()
    return result


def backup_bundle(dest: Path, settings: Settings) -> Path:
    target = dest.resolve()
    if target.exists() or target == settings.DATA_DIR.resolve() or any(
        target.is_relative_to((settings.DATA_DIR / name).resolve()) for name in ("images", "exports")
    ):
        raise ValueError("Use a new backup directory outside image/export storage")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".backup-", dir=target.parent))
    try:
        backup(temporary / "database.sqlite3", settings)
        for name in ("images", "exports"):
            source = settings.DATA_DIR / name
            if source.exists():
                # Refuse links before copytree can follow them outside private storage.
                _hashes(source)
                shutil.copytree(_native(source), _native(temporary / name))
            else:
                (temporary / name).mkdir()
        manifest = {"format": 1, "mock": settings.GEMINI_MOCK, "sha256": _hashes(temporary)}
        (temporary / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8")
        temporary.rename(target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return target


def restore_bundle(src: Path, settings: Settings) -> None:
    source = src.resolve()
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or manifest.get("mock") != settings.GEMINI_MOCK or manifest.get("sha256") != _hashes(source):
        raise ValueError("Invalid, damaged or wrong-mode backup bundle")
    database = source / "database.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or list(conn.execute("PRAGMA foreign_key_check")):
            raise ValueError("Invalid backup database")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone():
            raise ValueError("Not an application backup")
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    stage = _native(Path(tempfile.mkdtemp(prefix=".restore-", dir=settings.DATA_DIR)))
    moved, installed = [], []
    had_database = settings.db_path.exists()
    try:
        for name in ("images", "exports"):
            shutil.copytree(_native(source / name), stage / name)
        if had_database:
            backup(stage / "previous.sqlite3", settings)
        try:
            for name in ("images", "exports"):
                current = settings.DATA_DIR / name
                if current.exists():
                    current.rename(stage / (name + "-previous"))
                    moved.append(name)
                (stage / name).rename(current)
                installed.append(name)
            restore(database, settings)
        except BaseException:
            for name in installed:
                shutil.rmtree(settings.DATA_DIR / name)
            for name in moved:
                (stage / (name + "-previous")).rename(settings.DATA_DIR / name)
            if had_database:
                restore(stage / "previous.sqlite3", settings)
            raise
    finally:
        shutil.rmtree(stage)
