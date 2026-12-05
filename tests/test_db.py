import json
import shutil
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from app.db import MIGRATIONS_DIR, backup, connect, migrate, restore, tx, tx_immediate
from app.main import WorkerFileLock
from app.models import utcnow


def _migration_versions():
    return sorted({int(path.name.split("_", 1)[0]) for path in MIGRATIONS_DIR.iterdir()
                   if path.suffix in (".sql", ".py") and path.name.split("_", 1)[0].isdigit()})


def test_migrations_idempotent_and_seed_hashes(settings):
    import hashlib
    from app.config import ROOT_DIR
    assert migrate(settings) == _migration_versions()
    assert migrate(settings) == []
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == len(_migration_versions())
        prompt = conn.execute("SELECT * FROM prompt_versions").fetchone()
        assert prompt["hash"] == hashlib.sha256((ROOT_DIR / "prompts/default.md").read_text(encoding="utf-8").encode()).hexdigest()
        assert prompt["base_version"] == hashlib.sha256((ROOT_DIR / "prompts/base_guardrails.md").read_text(encoding="utf-8").encode()).hexdigest()
        profile = json.loads(conn.execute("SELECT constraints_json FROM marketplace_profiles").fetchone()[0])
        assert profile["title_max_chars"] == 140 and profile["title_min_chars"] == 115
        assert profile["tag_target_count"] == 13 and not profile["allow_hashtags"]
        assert json.loads(conn.execute("SELECT value_json FROM app_settings WHERE key='queue_paused'").fetchone()[0]) is False


def test_upgrade_keeps_historical_owner_and_foreign_keys(settings, tmp_path):
    previous = tmp_path / 'previous-migrations'
    previous.mkdir()
    for path in MIGRATIONS_DIR.iterdir():
        if path.is_file() and path.name[:3] in {'001', '002', '003'}:
            shutil.copy2(path, previous / path.name)
    migrate(settings, migrations_dir=previous)
    with closing(connect(settings)) as conn:
        conn.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES('old','previous-user','old-hash','staff',?)", (utcnow(),))
        product_id = _product(conn, 'old', None)
    assert migrate(settings) == [4]
    assert migrate(settings) == []
    with closing(connect(settings)) as conn:
        assert conn.execute('SELECT owner_id FROM products WHERE id=?', (product_id,)).fetchone()[0] == 'old'
        assert conn.execute("SELECT password_hash FROM users WHERE id='old'").fetchone()[0] == 'old-hash'
        assert conn.execute("SELECT role FROM users WHERE username='local'").fetchone()[0] == 'admin'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_connection_pragmas_and_rollback(db, settings):
    assert db.isolation_level is None
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert isinstance(db.execute("SELECT 1 AS value").fetchone(), sqlite3.Row)
    with pytest.raises(RuntimeError):
        with tx(db):
            db.execute("INSERT INTO app_settings VALUES('rollback','true')")
            raise RuntimeError()
    assert db.execute("SELECT 1 FROM app_settings WHERE key='rollback'").fetchone() is None
    with pytest.raises(sqlite3.IntegrityError):
        with tx_immediate(db):
            db.execute("INSERT INTO sessions VALUES('x','x','unknown','now',NULL,'now')")


def _product(conn, user_id, clock):
    product_id = str(uuid4())
    now = utcnow(clock)
    conn.execute("INSERT INTO products(id,owner_id,created_at,updated_at) VALUES(?,?,?,?)", (product_id, user_id, now, now))
    return product_id


def test_partial_unique_active_job_and_revisions(db, create_user, fake_clock):
    user = create_user()
    product_id = _product(db, user["id"], fake_clock)
    now = utcnow(fake_clock)
    def insert_job(state, mode="generate_all"):
        conn_id = str(uuid4())
        db.execute("INSERT INTO jobs(id,user_id,product_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?, ?,?)", (conn_id, user["id"], product_id, mode, state, conn_id, "{}", now, now))
        return conn_id
    job_id = insert_job("queued")
    for state in ("queued", "running", "retry_wait", "waiting_quota"):
        with pytest.raises(sqlite3.IntegrityError):
            insert_job(state)
    insert_job("queued", "refresh_from_title")
    insert_job("succeeded")
    db.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (job_id,))
    insert_job("queued")
    db.execute("INSERT INTO listing_revisions(id,product_id,revision_no,source,created_at) VALUES('r1',?,1,'manual',?)", (product_id, now))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO listing_revisions(id,product_id,revision_no,source,created_at) VALUES('r2',?,1,'manual',?)", (product_id, now))


def test_backup_restore_roundtrip(settings, create_user, fake_clock, tmp_path):
    user = create_user()
    with tx_immediate(settings=settings) as conn:
        product_id = _product(conn, user["id"], fake_clock)
        now = utcnow(fake_clock)
        conn.execute("INSERT INTO listing_revisions(id,product_id,revision_no,source,created_at) VALUES('r',?,1,'manual',?)", (product_id, now))
        conn.execute("UPDATE products SET current_revision_id='r' WHERE id=?", (product_id,))
        conn.execute("INSERT INTO jobs(id,user_id,product_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at) VALUES('j',?,?,'generate_all','queued','key','{}',?,?)", (user["id"], product_id, now, now))
        conn.execute("INSERT INTO api_attempts(id,job_id,user_id,mode,project_label,model,started_at,quota_date) VALUES('a','j',?,'generate_all','project','gemini-3.1-flash-lite',?,'2026-01-01')", (user["id"], now))
    dest = backup(tmp_path / "snapshot.sqlite3", settings)
    with tx_immediate(settings=settings) as conn:
        conn.execute("UPDATE users SET username='changed' WHERE username='staff'")
    restore(dest, settings)
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT username FROM users WHERE username='staff'").fetchone()[0] == "staff"
        assert conn.execute("SELECT current_revision_id FROM products").fetchone()[0] == "r"
        assert conn.execute("SELECT quota_date FROM api_attempts").fetchone()[0] == "2026-01-01"
        assert conn.execute("SELECT state FROM jobs").fetchone()[0] == "queued"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not list(conn.execute("PRAGMA foreign_key_check"))


def test_pending_migration_backup_and_failed_migration_rollback(settings, migrated_db, tmp_path):
    directory = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, directory, ignore=shutil.ignore_patterns("__pycache__"))
    current = max(_migration_versions())
    extra_version = current + 1
    (directory / f"{extra_version:03d}_extra.sql").write_text("CREATE TABLE extra(id TEXT PRIMARY KEY);", encoding="utf-8")
    assert migrate(settings, migrations_dir=directory) == [extra_version]
    snapshots = list((settings.DATA_DIR / "backups").glob("*.sqlite3"))
    assert len(snapshots) == 1
    with closing(sqlite3.connect(snapshots[0])) as old:
        assert old.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == current
    (directory / f"{extra_version + 1:03d}_fail.sql").write_text("CREATE TABLE rolled_back(id TEXT); INSERT INTO missing VALUES(1);", encoding="utf-8")
    with pytest.raises(sqlite3.OperationalError):
        migrate(settings, migrations_dir=directory)
    with closing(connect(settings)) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='rolled_back'").fetchone() is None
        assert conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == extra_version


def test_worker_lock_exclusive_and_released(tmp_path):
    path = tmp_path / "worker.lock"
    first, second = WorkerFileLock(path), WorkerFileLock(path)
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_lifespan_worker_lock_and_shutdown(settings, fake_clock, fake_gemini, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.services import queue

    calls = []
    class StubWorker:
        def stop(self):
            calls.append("stop")

    def start_worker(**kwargs):
        calls.append("start")
        assert kwargs["gemini_client"] is fake_gemini
        return StubWorker()
    monkeypatch.setattr(queue, "start_worker", start_worker)
    first = create_app(settings, fake_gemini, fake_clock)
    second = create_app(settings, fake_gemini, fake_clock)
    with TestClient(first):
        assert first.state.worker_running
        with TestClient(second):
            assert not second.state.worker_running
        assert calls == ["start"]
    assert calls == ["start", "stop"]
    with TestClient(second):
        assert second.state.worker_running
    assert calls == ["start", "stop", "start", "stop"]
