"""Strict Gemini output and profile/auth wire schemas; other workers append here."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import Role


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(StrictModel):
    product_type: str
    visible_text: str
    design_summary: str


class Metadata(StrictModel):
    title: str
    description: str
    tags: list[str]
    visual_evidence: Evidence
    needs_review: bool
    warnings: list[str]


class RefreshMetadata(StrictModel):
    description: str
    tags: list[str]
    needs_review: bool
    warnings: list[str]


class ProfileConstraints(StrictModel):
    id: str = Field(default="general-en", min_length=1, max_length=128)
    name: str = Field(default="General Ecommerce (internal defaults)", min_length=1, max_length=256)
    language: str = Field(default="en-US", min_length=1, max_length=64)
    title_max_chars: int = Field(default=140, gt=0)
    title_min_chars: int = Field(default=115, ge=0)
    description_min_chars: int = Field(default=100, ge=0)
    description_max_chars: int = Field(default=1500, gt=0)
    tag_target_count: int = Field(default=13, gt=0)
    tag_max_chars: int = Field(default=30, gt=0)
    forbidden_terms: list[str] = Field(default_factory=lambda: ["Official", "Officially", "Licensed", "Authentic", "Genuine", "Merchandise", "Merch"])
    title_forbidden_chars: list[str] = Field(default_factory=lambda: [";", ":"])
    tag_delimiter: str = Field(default=", ", min_length=1)
    allow_hashtags: bool = False
    description_format: Literal["plain_text"] = "plain_text"
    system_prompt_version: int = Field(default=1, gt=0)

    @model_validator(mode="after")
    def validate_ranges(self) -> "ProfileConstraints":
        if self.title_min_chars > self.title_max_chars or self.description_min_chars > self.description_max_chars:
            raise ValueError("Minimum length cannot exceed maximum length")
        if any(len(c) != 1 for c in self.title_forbidden_chars):
            raise ValueError("Forbidden title characters must be individual characters")
        if any(not term.strip() for term in self.forbidden_terms):
            raise ValueError("Forbidden terms cannot be empty")
        return self


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class UserResponse(StrictModel):
    id: str
    username: str
    role: Role
    active: bool


class AuthResponse(StrictModel):
    user: UserResponse
    csrf_token: str


class OkResponse(StrictModel):
    ok: bool = True
