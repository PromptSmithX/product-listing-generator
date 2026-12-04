"""Canonical input cache, restricted to an owner's approved current revisions."""
import hashlib
import json
from contextlib import closing
from typing import Any
from app.config import Settings
from app.db import connect

PREPROCESS_VERSION = "1"


def make_cache_key(*, image_hashes: list[str], facts: dict[str, Any], profile_id: str, profile_version: int, language: str, prompt_hash: str, model: str, mode: str, approved_title: str | None = None, preprocess_version: str = PREPROCESS_VERSION) -> str:
    payload = dict(image_hashes=image_hashes, facts=facts, profile_id=profile_id, profile_version=profile_version,
                   language=language, prompt_hash=prompt_hash, model=model, mode=mode,
                   approved_title=approved_title, preprocess_version=preprocess_version)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def lookup(cache_key: str, *, owner_id: str, settings: Settings) -> dict[str, Any] | None:
    with closing(connect(settings)) as conn:
        rows = conn.execute("SELECT r.* FROM listing_revisions r JOIN products p ON p.current_revision_id=r.id WHERE p.owner_id=? AND r.cache_key=? AND r.approval_state='approved' AND r.stale=0 ORDER BY r.created_at DESC,r.id", (owner_id, cache_key))
        for row in rows:
            if not json.loads(row["errors_json"]) and not row["needs_review"]:
                return dict(row)
    return None
