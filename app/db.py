"""SQLite access with explicit transactions and recoverable versioned migrations."""
import importlib.util
import sqlite3
from contextlib import AbstractContextManager, closing, contextmanager
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from app.config import Settings, get_settings
from app.models import utcnow
from app.paths import resource_path

MIGRATIONS_DIR = resource_path("app/migrations")


def connect(settings: Settings | None = None) -> sqlite3.Connection:
    """Return a caller-owned connection; callers must close it (with closing())."""
    path = (settings or get_settings()).db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def _transaction(conn: sqlite3.Connection | None, settings: Settings | None, immediate: bool) -> Iterator[sqlite3.Connection]:
    owned = conn is None
    db = conn if conn is not None else connect(settings)
    try:
        db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
    finally:
        if owned:
            db.close()


def tx(conn: sqlite3.Connection | None = None, *, settings: Settings | None = None) -> AbstractContextManager[sqlite3.Connection]:
    """Atomic explicit BEGIN; closes only a connection created by this helper."""
    return _transaction(conn, settings, False)


def tx_immediate(conn: sqlite3.Connection | None = None, *, settings: Settings | None = None) -> AbstractContextManager[sqlite3.Connection]:
    """Atomic BEGIN IMMEDIATE, for claims/reservations and revision comparisons."""
    return _transaction(conn, settings, True)


def backup(dest: Path | str, settings: Settings | None = None) -> Path:
    """Consistent database-only snapshot using sqlite backup; images copied separately."""
    cfg = settings or get_settings()
    target = Path(dest)
    if target.resolve() == cfg.db_path.resolve():
        raise ValueError("Backup destination must differ from live database")
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(cfg)) as source, closing(sqlite3.connect(target)) as destination:
        source.backup(destination)
    return target


def restore(src: Path | str, settings: Settings | None = None) -> None:
    """Restore database-only snapshot; operator must stop the app/worker first."""
    cfg = settings or get_settings()
    source_path = Path(src).resolve()
    if not source_path.is_file() or source_path == cfg.db_path.resolve():
        raise ValueError("Restore source must be an existing separate database")
    with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup integrity check failed")
        if not source.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone():
            raise ValueError("Source is not an application backup")
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with closing(connect(cfg)) as destination:
            source.backup(destination)


def _execute_sql(conn: sqlite3.Connection, text: str) -> None:
    # executescript() implicitly commits; execute individual complete statements instead.
    statement = ""
    for char in text:
        statement += char
        if char == ";" and sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        conn.execute(statement)


def migrate(settings: Settings | None = None, *, migrations_dir: Path | None = None) -> list[int]:
    """Apply ordered NNN SQL + optional Python upgrade(conn, settings), atomically per version.

    Existing nonempty databases receive a sqlite backup before any pending migrations.
    The write lock is taken before inspecting versions so concurrent startups re-check.
    """
    cfg = settings or get_settings()
    directory = migrations_dir or MIGRATIONS_DIR
    grouped: dict[int, list[Path]] = {}
    for path in sorted(directory.iterdir()):
        prefix = path.name.split("_", 1)[0]
        if prefix.isdigit() and path.suffix in (".sql", ".py"):
            grouped.setdefault(int(prefix), []).append(path)
    applied: list[int] = []
    with closing(connect(cfg)) as conn:
        # A backup on a separate read connection is safe under a WAL write lock.
        with tx_immediate(conn):
            nonempty = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone())
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
            known = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            pending = sorted(set(grouped) - known)
            if pending and nonempty:
                stamp = utcnow().replace(":", "").replace("+", "_")
                backup(cfg.DATA_DIR / "backups" / f"pre-migrate-{stamp}-{uuid4().hex[:8]}.sqlite3", cfg)
        for version in sorted(grouped):
            with tx_immediate(conn):
                if conn.execute("SELECT 1 FROM schema_migrations WHERE version=?", (version,)).fetchone():
                    continue
                paths = sorted(grouped[version], key=lambda p: p.suffix != ".sql")
                for path in paths:
                    if path.suffix == ".sql":
                        _execute_sql(conn, path.read_text(encoding="utf-8"))
                    else:
                        spec = importlib.util.spec_from_file_location(f"plg_migration_{version}", path)
                        if spec is None or spec.loader is None:
                            raise RuntimeError("Cannot load migration")
                        module = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(module)
                        module.upgrade(conn, cfg)
                conn.execute("INSERT INTO schema_migrations VALUES(?,?,?)", (version, ",".join(p.name for p in paths), utcnow()))
                applied.append(version)
    return applied
