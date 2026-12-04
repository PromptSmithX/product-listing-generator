"""T3 owns profile rules; never call Gemini to repair a field."""
from dataclasses import dataclass
from app.schemas import Metadata, ProfileConstraints, RefreshMetadata


@dataclass(frozen=True)
class ValidationResult:
    metadata: Metadata | RefreshMetadata
    errors: list[str]
    warnings: list[str]


def normalize_text(value: str) -> str:
    """Unicode NFC, normalize whitespace (preserve description paragraph breaks)."""
    raise NotImplementedError


def validate_metadata(metadata: Metadata | RefreshMetadata, profile: ProfileConstraints, *, approved_title: str | None = None) -> ValidationResult:
    """Normalize/dedupe tags case-insensitively, remove # if forbidden, check hard
    maxima/count/forbidden words & title chars; minimum title is warning only.
    Preserve content (no truncation/padding), use title anchor on refresh, add language,
    consistency/IP warnings. errors block approval; warnings need acknowledgment.
    """
    raise NotImplementedError
