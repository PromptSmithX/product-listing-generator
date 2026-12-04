import pytest
from app.schemas import Evidence, Metadata, ProfileConstraints, RefreshMetadata
from app.services.validation import normalize_text, validate_metadata


def meta(**updates):
    values = dict(title="Mountain Shirt", description="Grounded description " * 8,
                  tags=[f"tag {i}" for i in range(13)],
                  visual_evidence=Evidence(product_type="Shirt", visible_text="", design_summary="Mountain"),
                  needs_review=False, warnings=[])
    values.update(updates)
    return Metadata(**values)


def test_nfc_whitespace_and_paragraphs():
    assert normalize_text("  cafe\u0301\t one \r\n\r\n two  ") == "café one\n\ntwo"


def test_tags_unicode_casefold_and_hash():
    profile = ProfileConstraints(tag_target_count=3)
    result = validate_metadata(meta(tags=[" #Cafe\u0301 ", "CAFÉ", "", "Straße", "STRASSE", "#last"]), profile)
    assert result.metadata.tags == ["Café", "Straße", "last"]
    assert not result.errors
    assert result.warnings
    allowed = validate_metadata(meta(tags=["#yes"]), profile.model_copy(update={"allow_hashtags": True}))
    assert allowed.metadata.tags == ["#yes"]


@pytest.mark.parametrize("title", ["Official Shirt", "a LICENSED shirt", "shirt; gift", "x" * 141])
def test_title_hard_fail(title):
    assert validate_metadata(meta(title=title), ProfileConstraints()).errors


def test_boundaries_min_title_and_no_truncation():
    result = validate_metadata(meta(title="Unofficially designed merchandiseable gift"), ProfileConstraints())
    assert not result.errors
    assert result.warnings
    long = "x" * 160
    assert validate_metadata(meta(title=long), ProfileConstraints()).metadata.title == long


@pytest.mark.parametrize("updates", [dict(description="short"), dict(description="x" * 1501), dict(tags=["one"]), dict(tags=["x" * 31] + [str(i) for i in range(12)])])
def test_description_tag_hard_fail(updates):
    assert validate_metadata(meta(**updates), ProfileConstraints()).errors


def test_refresh_title_anchor_and_language_warning():
    data = RefreshMetadata(description="猫" * 120, tags=[str(i) for i in range(13)], needs_review=False, warnings=[])
    result = validate_metadata(data, ProfileConstraints(), approved_title="Mountain Shirt")
    assert not result.errors
    assert any("Language" in w for w in result.warnings)
    assert not hasattr(result.metadata, "title")


@pytest.mark.parametrize("product_type,title,expect_warning", [
    ("Hoodie", "Mountain Retro Poster Wall Art", True),
    ("Hoodie", "Mountain Retro Hoodie Sweatshirt", False),
    ("Hoodie", "Mountain Retro Hooded Sweatshirt", False),
    ("T-Shirt", "Funny Cat Graphic Tee For Cat Lovers", False),
    ("T-Shirt", "Funny Cat Ceramic Mug", True),
    ("Poster", "Halloween Pumpkin Wall Art Print", False),
    ("Auto", "Mountain Retro Poster Wall Art", False),
    ("áo", "Mountain Retro Poster Wall Art", False),
    ("áo hoodie", "Mountain Retro Shirt", False),
])
def test_ascii_non_auto_product_type_warning_only(product_type, title, expect_warning):
    result = validate_metadata(meta(title=title), ProfileConstraints(title_min_chars=10), product_type=product_type)
    assert not result.errors
    has_type_warning = any("verified product type" in w for w in result.warnings)
    assert has_type_warning is expect_warning


def test_refresh_checks_approved_title_against_ascii_product_type():
    data = RefreshMetadata(description="Grounded description " * 8, tags=[f"tag {i}" for i in range(13)], needs_review=False, warnings=[])
    result = validate_metadata(data, ProfileConstraints(title_min_chars=10), approved_title="Mountain Retro Poster", product_type="Hoodie")
    assert not result.errors
    assert any("Hoodie" in w for w in result.warnings)
