"""T3 owns whitelist substitution and untrusted task-data construction."""
from typing import Any
from app.schemas import Evidence, ProfileConstraints

TEMPLATE_VARIABLES = frozenset({"language", "marketplace", "title_max_chars", "tag_target_count", "tag_max_chars", "description_max_chars"})


def compose_prompt(*, business_prompt: str, profile: ProfileConstraints, marketplace: str, language: str, base_guardrails: str | None = None) -> str:
    """Prepend immutable file base (or injected test base); literal regex substitution
    only for TEMPLATE_VARIABLES. Reject unknown placeholders/code and profile conflicts.
    Never put filenames/facts/user titles into system role.
    """
    raise NotImplementedError


def detect_conflicts(prompt: str, profile: ProfileConstraints) -> list[str]:
    """Conservative heuristic errors for explicit length/tag requirements exceeding
    profile or incompatible output formats; unresolved templates are not numeric limits.
    """
    raise NotImplementedError


def build_task_data(*, mode: str, profile: ProfileConstraints, verified_facts: dict[str, Any], language: str, product_type: str = "Auto", approved_title: str | None = None, visual_evidence: Evidence | None = None) -> dict[str, Any]:
    """Allowlisted JSON data only, exact approved_title in refresh; no host paths,
    user names/IDs, API key or instructions promoted from product data.
    """
    raise NotImplementedError
