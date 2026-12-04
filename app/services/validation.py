"""Local, deterministic normalization and marketplace validation."""
import re
import unicodedata
from dataclasses import dataclass

from app.schemas import Metadata, ProfileConstraints, RefreshMetadata


@dataclass(frozen=True)
class ValidationResult:
    metadata: Metadata | RefreshMetadata
    errors: list[str]
    warnings: list[str]


_PRODUCT_TYPE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "t-shirt": ("t-shirt", "t shirt", "tshirt", "shirt", "tee", "tee shirt", "graphic tee"),
    "t shirt": ("t-shirt", "t shirt", "tshirt", "shirt", "tee", "tee shirt", "graphic tee"),
    "tshirt": ("t-shirt", "t shirt", "tshirt", "shirt", "tee", "tee shirt", "graphic tee"),
    "shirt": ("shirt", "t-shirt", "t shirt", "tshirt", "tee"),
    "tee": ("tee", "t-shirt", "t shirt", "tshirt", "shirt"),
    "sweatshirt": ("sweatshirt", "crewneck", "crew neck", "pullover", "sweater"),
    "hoodie": ("hoodie", "hooded sweatshirt", "hooded pullover"),
    "tank top": ("tank top", "tank", "sleeveless"),
    "long sleeve": ("long sleeve", "long sleeve shirt", "long sleeve tee", "shirt", "tee"),
    "baseball jersey": ("baseball jersey", "jersey shirt", "button up jersey", "jersey"),
    "mug": ("mug", "coffee mug", "coffee cup", "cup"),
    "poster": ("poster", "print", "wall art", "wall decor"),
    "canvas": ("canvas", "canvas art", "wall art", "canvas print"),
    "tote bag": ("tote bag", "tote", "canvas bag", "bag"),
    "phone case": ("phone case", "case", "phone cover"),
    "sticker": ("sticker", "decal", "vinyl sticker"),
    "pillow": ("pillow", "throw pillow", "cushion"),
    "blanket": ("blanket", "throw", "quilt"),
    "cap": ("cap", "hat", "baseball cap"),
    "ornament": ("ornament", "keepsake"),
}


def _title_matches_product_type(title: str, product_type: str) -> bool:
    key = " ".join(product_type.casefold().replace("-", " ").split())
    candidates = _PRODUCT_TYPE_SYNONYMS.get(key, (product_type,))
    for term in dict.fromkeys((product_type, *candidates)):
        parts = [re.escape(part) for part in re.split(r"[-\s]+", term.strip()) if part]
        if not parts:
            continue
        pattern = r"(?<!\w)" + r"[-\s]+".join(parts) + r"s?(?!\w)"
        if re.search(pattern, title, re.IGNORECASE):
            return True
    return False


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in value.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def validate_metadata(metadata: Metadata | RefreshMetadata, profile: ProfileConstraints,
                      *, approved_title: str | None = None, product_type: str | None = None) -> ValidationResult:
    errors: list[str] = []
    warnings = [normalize_text(w) for w in metadata.warnings if normalize_text(w)]
    data = metadata.model_dump()
    data["description"] = normalize_text(metadata.description)
    tags: list[str] = []
    seen: set[str] = set()
    for value in metadata.tags:
        tag = " ".join(normalize_text(value).split())
        if not profile.allow_hashtags:
            tag = tag.lstrip("#").strip()
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            tags.append(tag)
    data["tags"] = tags
    title = normalize_text(approved_title or "")
    if isinstance(metadata, Metadata):
        title = " ".join(normalize_text(metadata.title).split())
        data["title"] = title
        data["visual_evidence"] = {k: normalize_text(v) for k, v in data["visual_evidence"].items()}
    if len(title) > profile.title_max_chars:
        errors.append(f"Title exceeds {profile.title_max_chars} characters.")
    if len(title) < profile.title_min_chars:
        warnings.append(f"Title is shorter than {profile.title_min_chars} characters.")
    if not title:
        errors.append("Title is required.")
    if any(c in title for c in profile.title_forbidden_chars):
        errors.append("Title contains forbidden characters.")
    for term in profile.forbidden_terms:
        if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", title, re.IGNORECASE):
            errors.append(f"Title contains forbidden term: {term}.")
    if len(data["description"]) < profile.description_min_chars:
        errors.append(f"Description is shorter than {profile.description_min_chars} characters.")
    if len(data["description"]) > profile.description_max_chars:
        errors.append(f"Description exceeds {profile.description_max_chars} characters.")
    if len(tags) != profile.tag_target_count:
        errors.append(f"Expected {profile.tag_target_count} distinct tags; received {len(tags)}.")
    if any(len(t) > profile.tag_max_chars for t in tags):
        errors.append(f"Tags must not exceed {profile.tag_max_chars} characters.")
    text = title + " " + data["description"]
    letters = [c for c in text if c.isalpha()]
    if profile.language.lower().startswith("en") and letters and sum(c.isascii() for c in letters) / len(letters) < .7:
        warnings.append("Language may differ from the English profile; review manually.")
    pt = " ".join(normalize_text(product_type or "").split())
    if title and pt and pt.casefold() != "auto" and pt.isascii() and not _title_matches_product_type(title, pt):
        warnings.append(f"Title does not mention verified product type ({pt}) or a known synonym; review manually.")
    warnings = list(dict.fromkeys(warnings))
    data["warnings"] = warnings
    return ValidationResult(type(metadata).model_validate(data), errors, warnings)
