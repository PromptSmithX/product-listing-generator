"""Provider boundary: deterministic offline fake and typed, sanitized failures."""
import copy
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Protocol

from app.config import Settings
from app.schemas import Evidence, Metadata, RefreshMetadata

ErrorKind = Literal["rate_rpm", "rate_rpd", "rate_unknown", "server", "timeout", "bad_request", "auth", "model_not_found", "safety", "empty", "truncated", "invalid_json"]
ERROR_KINDS = {"rate_rpm", "rate_rpd", "rate_unknown", "server", "timeout", "bad_request", "auth", "model_not_found", "safety", "empty", "truncated", "invalid_json"}


@dataclass(frozen=True)
class GeminiResult:
    parsed: Metadata | RefreshMetadata
    raw_text: str
    finish_reason: str = "STOP"
    input_tokens: int = 100
    output_tokens: int = 100
    latency_ms: int = 10


class GeminiClient(Protocol):
    def generate(self, *, system_prompt: str, task_data: dict[str, Any], images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult:
        """Make exactly one provider request; caller reserves every attempt beforehand."""
        ...


class GeminiError(Exception):
    kind: ErrorKind

    def __init__(self, kind: ErrorKind, message: str = "Gemini request failed.", *, retry_after_seconds: float | None = None) -> None:
        if kind not in ERROR_KINDS:
            raise ValueError("Unknown Gemini error kind")
        if retry_after_seconds is not None and retry_after_seconds < 0:
            raise ValueError("Retry delay cannot be negative")
        super().__init__(message)
        self.kind = kind
        self.retry_after_seconds = retry_after_seconds


class GeminiRateLimitError(GeminiError):
    def __init__(self, kind: Literal["rate_rpm", "rate_rpd", "rate_unknown"] = "rate_unknown", *, retry_after_seconds: float | None = None) -> None:
        if kind not in {"rate_rpm", "rate_rpd", "rate_unknown"}:
            raise ValueError("Expected rate-limit kind")
        super().__init__(kind, "Provider rate limit reached.", retry_after_seconds=retry_after_seconds)


class GeminiServerError(GeminiError):
    def __init__(self, *, retry_after_seconds: float | None = None) -> None:
        super().__init__("server", "Provider is temporarily unavailable.", retry_after_seconds=retry_after_seconds)


class GeminiTimeoutError(GeminiError):
    def __init__(self) -> None:
        super().__init__("timeout", "Provider request timed out; quota may have been consumed.")


class GeminiRequestError(GeminiError):
    def __init__(self, kind: Literal["bad_request", "auth", "model_not_found"]) -> None:
        if kind not in {"bad_request", "auth", "model_not_found"}:
            raise ValueError("Expected request configuration kind")
        super().__init__(kind, "Provider request configuration must be reviewed.")


class GeminiOutputError(GeminiError):
    def __init__(self, kind: Literal["safety", "empty", "truncated", "invalid_json"]) -> None:
        if kind not in {"safety", "empty", "truncated", "invalid_json"}:
            raise ValueError("Expected output kind")
        super().__init__(kind, "Provider returned no usable structured output.")


class FakeGeminiClient:
    """Offline deterministic fixture, not image understanding.

    Pass scripted results/exceptions to __init__ or push(). FIFO scripts take
    precedence; after exhaustion the default is generated from task_data.
    Calls are deep copies, including failures, so assertions cannot be mutated.
    """
    def __init__(self, script: Iterable[GeminiResult | Exception] = ()) -> None:
        self.script = deque(script)
        self.calls: list[dict[str, Any]] = []

    def push(self, *outcomes: GeminiResult | Exception) -> None:
        self.script.extend(outcomes)

    def generate(self, *, system_prompt: str, task_data: dict[str, Any], images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult:
        self.calls.append(copy.deepcopy({"system_prompt": system_prompt, "task_data": task_data, "images": images, "refresh": refresh}))
        if self.script:
            outcome = self.script.popleft()
            if isinstance(outcome, Exception):
                raise outcome
            return copy.deepcopy(outcome)
        facts = task_data.get("verified_facts", {})
        facts = facts if isinstance(facts, dict) else {}
        product_type = " ".join(str(facts.get("product_type") or task_data.get("product_type") or "Graphic Shirt").split())[:35]
        if product_type.casefold() == "auto":
            product_type = "Graphic Shirt"
        subject = " ".join(str(facts.get("design_summary") or facts.get("subject") or "Mountain Nature").split())[:32]
        title = f"{subject} {product_type}, {subject} Design, {product_type} Graphic, Nature Inspired Style, Everyday Gift Idea"[:140].rstrip(" ,")
        profile = task_data.get("profile", {})
        profile = profile if isinstance(profile, dict) else {}
        title = title[:int(profile.get("title_max_chars", 140))].rstrip(" ,")
        anchor = str(task_data.get("approved_title", "")) if refresh else title
        description = (f"{anchor} features the supplied design theme in a clear, expressive presentation. "
                       "Use the product images and verified facts to review the design before publishing this listing.")
        description = description[:int(profile.get("description_max_chars", 1500))]
        words = re.findall(r"[\w'-]+", anchor.lower()) or ["graphic", "design"]
        # Phrases use the title's vocabulary; the fake does not infer image facts.
        candidates = [" ".join(words[i:i + size]) for size in (2, 3, 1) for i in range(len(words) - size + 1)]
        candidates.extend(f"{word} {qualifier}" for qualifier in ("design", "graphic", "style", "gift", "theme", "art", "idea", "motif", "inspired", "pattern", "aesthetic", "present", "design idea") for word in words)
        tags = list(dict.fromkeys(p for p in candidates if len(p) <= int(profile.get("tag_max_chars", 30))))
        tags = tags[:int(profile.get("tag_target_count", 13))]
        common = {"description": description, "tags": tags, "needs_review": False, "warnings": []}
        parsed = RefreshMetadata(**common) if refresh else Metadata(title=title, visual_evidence=Evidence(product_type=product_type, visible_text="", design_summary=subject), **common)
        return GeminiResult(parsed=parsed, raw_text=parsed.model_dump_json())


class RealGeminiClient:
    def __init__(self, settings: Settings) -> None:
        """T2: configure google-genai, attempts=1, timeout; never expose the key."""
        raise NotImplementedError

    def generate(self, *, system_prompt: str, task_data: dict[str, Any], images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult:
        """T2: structured output, MINIMAL thinking, one request, sanitized errors."""
        raise NotImplementedError


def classify_error(exc: Exception) -> GeminiError:
    """T2: classify SDK failure/RetryInfo without including raw error text or key."""
    raise NotImplementedError
