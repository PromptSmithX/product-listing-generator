"""T2 owns canonical exact-input cache scoped to listing owner."""
from typing import Any
from app.config import Settings

PREPROCESS_VERSION = "1"


def make_cache_key(*, image_hashes: list[str], facts: dict[str, Any], profile_id: str, profile_version: int, language: str, prompt_hash: str, model: str, mode: str, approved_title: str | None = None, preprocess_version: str = PREPROCESS_VERSION) -> str:
    """SHA256 canonical sorted JSON; preserve image order and every argument."""
    raise NotImplementedError


def lookup(cache_key: str, *, owner_id: str, settings: Settings) -> dict[str, Any] | None:
    """Only same-owner, approved, nonstale current revisions without hard errors;
    returns revision row. Reuse creates a draft; never cache failures/unapproved data.
    """
    raise NotImplementedError
