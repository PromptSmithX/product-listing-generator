import pytest
from pydantic import ValidationError

from app.schemas import Metadata, RefreshMetadata
from app.services.gemini import FakeGeminiClient, GeminiError, GeminiOutputError, GeminiRateLimitError, GeminiRequestError, GeminiServerError, GeminiTimeoutError


def call(fake, data=None, refresh=False):
    return fake.generate(system_prompt="test system prompt", task_data=data or {"mode": "generate_all", "verified_facts": {"product_type": "Shirt", "subject": "Mountain"}}, images=[(b"fake-image", "image/png")], refresh=refresh)


def test_deterministic_metadata_and_calls(fake_gemini):
    data = {"verified_facts": {"subject": "Mountain", "product_type": "Shirt"}, "profile": {"tag_target_count": 13}}
    first = call(fake_gemini, data)
    second = call(fake_gemini, data)
    assert first == second
    assert isinstance(first.parsed, Metadata)
    assert len(first.parsed.title) <= 140
    assert len(first.parsed.tags) == len(set(first.parsed.tags)) == 13
    assert all(len(tag) <= 30 and not tag.startswith("#") for tag in first.parsed.tags)
    assert Metadata.model_validate_json(first.raw_text) == first.parsed
    assert len(fake_gemini.calls) == 2
    data["verified_facts"]["subject"] = "changed"
    assert fake_gemini.calls[0]["task_data"]["verified_facts"]["subject"] == "Mountain"


def test_refresh_schema_no_title(fake_gemini):
    result = call(fake_gemini, {"approved_title": "The User Title"}, refresh=True)
    assert isinstance(result.parsed, RefreshMetadata)
    assert "title" not in result.parsed.model_dump()
    assert "The User Title" in result.parsed.description
    assert len(result.parsed.tags) == 13
    short = call(fake_gemini, {"approved_title": "X"}, refresh=True)
    assert len(short.parsed.tags) == len(set(short.parsed.tags)) == 13


def test_scripted_failures_results_and_exhaustion():
    result = call(FakeGeminiClient())
    errors = [GeminiRateLimitError("rate_rpm", retry_after_seconds=9), GeminiServerError(), GeminiTimeoutError(), GeminiRequestError("auth"), GeminiOutputError("invalid_json")]
    fake = FakeGeminiClient([*errors, result])
    for expected in errors:
        with pytest.raises(GeminiError) as caught:
            call(fake)
        assert caught.value is expected
    assert call(fake) == result
    assert isinstance(call(fake).parsed, Metadata)
    assert len(fake.calls) == 7
    assert errors[0].retry_after_seconds == 9
    fake.push(GeminiOutputError("safety"))
    with pytest.raises(GeminiError, match="structured"):
        call(fake)


def test_strict_model_output_no_extra_fields(fake_gemini):
    metadata = call(fake_gemini).parsed.model_dump()
    metadata["secret"] = "unexpected"
    with pytest.raises(ValidationError):
        Metadata.model_validate(metadata)
    refresh = {"description": "text", "tags": [], "needs_review": False, "warnings": [], "title": "must not rewrite"}
    with pytest.raises(ValidationError):
        RefreshMetadata.model_validate(refresh)
