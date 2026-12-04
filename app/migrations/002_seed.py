"""Seed immutable v1 prompt/profile from files, without business text in Python."""
import hashlib
import json
import sqlite3

from app.config import ROOT_DIR, Settings
from app.models import utcnow
from app.schemas import ProfileConstraints


def upgrade(conn: sqlite3.Connection, settings: Settings) -> None:
    text = (ROOT_DIR / "prompts/default.md").read_text(encoding="utf-8")
    base = (ROOT_DIR / "prompts/base_guardrails.md").read_text(encoding="utf-8")
    conn.execute(
        "INSERT INTO prompt_versions(id,preset_id,version,base_version,text,hash,created_at) VALUES(?,?,?,?,?,?,?)",
        ("general-en-v1", "general-en", 1, hashlib.sha256(base.encode()).hexdigest(), text, hashlib.sha256(text.encode()).hexdigest(), utcnow()),
    )
    profile = ProfileConstraints()
    conn.execute(
        "INSERT INTO marketplace_profiles(id,version,name,language,constraints_json,prompt_version_id,active) VALUES(?,?,?,?,?,?,1)",
        (profile.id, 1, profile.name, profile.language, profile.model_dump_json(), "general-en-v1"),
    )
    defaults = {"queue_paused": False, "per_user_daily_cap": None, "retention_days": 30,
                "auto_resume_after_reset": True, "external_used_adjustment": {}, "circuit_open": False}
    conn.executemany("INSERT INTO app_settings(key,value_json) VALUES(?,?)", [(k, json.dumps(v)) for k, v in defaults.items()])
