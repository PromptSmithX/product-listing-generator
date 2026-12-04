"""Literal template substitution; user data never becomes system instructions."""
import hashlib
import json
import re
from typing import Any

from app.auth import ApiError
from app.config import ROOT_DIR
from app.schemas import Evidence, ProfileConstraints

TEMPLATE_VARIABLES = frozenset({"language", "marketplace", "title_max_chars", "tag_target_count", "tag_max_chars", "description_max_chars"})
_VARIABLE = re.compile(r"{{\s*([a-z_]+)\s*}}")


def detect_conflicts(prompt: str, profile: ProfileConstraints) -> list[str]:
    conflicts: list[str] = []
    for line in re.split(r"[\n.!?]+", prompt):
        lowered = line.lower()
        if "character" in lowered or re.search(r"\bchars?\b", lowered):
            # The subject governs the sentence: references to the title inside a
            # description/tag instruction do not turn it into a title constraint.
            subject = re.search(r"\b(description|title|tags?)\b", lowered)
            field = subject[1] if subject else "title"
            limit = (profile.description_max_chars if field == "description" else
                     profile.tag_max_chars if field in ("tag", "tags") else profile.title_max_chars)
            for match in re.finditer(r"\b(\d+)(?:\s*[-–—]\s*(\d+))?\s*(?:characters?|chars?)\b", lowered):
                if int(match[2] or match[1]) > limit:
                    conflicts.append(f"Character requirement exceeds profile limit {limit}.")
        for match in re.finditer(r"\b(\d+)\s+(?:distinct\s+)?tags?\b", lowered):
            if int(match[1]) > profile.tag_target_count:
                conflicts.append(f"Tag requirement exceeds profile target {profile.tag_target_count}.")
    return list(dict.fromkeys(conflicts))


def compose_prompt(*, business_prompt: str, profile: ProfileConstraints, marketplace: str,
                   language: str, base_guardrails: str | None = None) -> str:
    base = base_guardrails if base_guardrails is not None else (ROOT_DIR / "prompts/base_guardrails.md").read_text(encoding="utf-8")
    values = {**profile.model_dump(), "language": language, "marketplace": marketplace}

    def substitute(match: re.Match[str]) -> str:
        name = match[1]
        if name not in TEMPLATE_VARIABLES:
            raise ApiError(422, "preset_conflict", "Unknown preset variable.")
        return str(values[name])

    text = _VARIABLE.sub(substitute, base + "\n\n" + business_prompt)
    if any(token in text for token in ("{{", "}}", "{%", "%}", "{#", "#}")):
        raise ApiError(422, "preset_conflict", "Unsupported preset template syntax.")
    conflicts = detect_conflicts(text, profile)
    if conflicts:
        raise ApiError(422, "preset_conflict", " ".join(conflicts))
    return text.replace("\r\n", "\n").replace("\r", "\n")


def prompt_hash(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()


def build_task_data(*, mode: str, profile: ProfileConstraints, verified_facts: dict[str, Any],
                    language: str, product_type: str = "Auto", approved_title: str | None = None,
                    visual_evidence: Evidence | None = None) -> dict[str, Any]:
    if mode not in ("generate_all", "refresh_from_title"):
        raise ApiError(422, "validation_failed", "Unsupported listing mode.")
    data: dict[str, Any] = {"mode": mode, "profile": profile.model_dump(),
                            "verified_facts": json.loads(json.dumps(verified_facts, ensure_ascii=False, allow_nan=False)),
                            "language": language, "product_type": product_type}
    if mode == "refresh_from_title":
        if not approved_title or not approved_title.strip():
            raise ApiError(409, "stale_revision", "A current title is required.")
        data["approved_title"] = approved_title
    if visual_evidence is not None:
        data["visual_evidence"] = visual_evidence.model_dump()
    return data
