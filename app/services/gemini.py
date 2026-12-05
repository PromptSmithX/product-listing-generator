"""Provider boundary: deterministic offline fake and typed, sanitized failures."""
import copy
import json
import re
import time
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Protocol

from app.config import Settings
from app.schemas import Evidence, Metadata, RefreshMetadata

ErrorKind = Literal["rate_rpm", "rate_rpd", "rate_unknown", "server", "timeout", "bad_request", "auth", "model_not_found", "safety", "empty", "truncated", "invalid_json"]
ERROR_KINDS = {"rate_rpm", "rate_rpd", "rate_unknown", "server", "timeout", "bad_request", "auth", "model_not_found", "safety", "empty", "truncated", "invalid_json"}


def sanitize_detail(value: str) -> str:
    """Redact credentials before truncation so a cut-off key cannot escape."""
    value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED]", value)
    value = re.sub(r'''(?i)\b(?:[a-z_-]*api[_-]?)?key\s*=\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s&;,]+)''', "key=[REDACTED]", value)
    value = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", value)
    return " ".join(value.split())


def gemini_json_schema(model: type[Metadata] | type[RefreshMetadata]) -> dict[str, Any]:
    """Inline Pydantic refs and omit unsupported schema annotations on the wire.

    Property names (including the required metadata field `title`) are data,
    not schema keywords. Strict extra-field rejection still happens locally.
    """
    source = model.model_json_schema()

    def clean(value: Any, refs: tuple[str, ...] = ()) -> Any:
        if isinstance(value, list):
            return [clean(item, refs) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            ref = value["$ref"]
            if not ref.startswith("#/") or ref in refs:
                raise ValueError("Unsupported or recursive output schema reference")
            target = source
            for part in ref[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
            return clean({**target, **{k: v for k, v in value.items() if k != "$ref"}}, (*refs, ref))
        return {key: ({name: clean(item, refs) for name, item in item_value.items()}
                      if key == "properties" else clean(item_value, refs))
                for key, item_value in value.items()
                if key not in {"additionalProperties", "additional_properties", "title", "$defs"}}

    return clean(source)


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

    def __init__(self, kind: ErrorKind, message: str = "Gemini request failed.", *, retry_after_seconds: float | None = None, detail: str | None = None) -> None:
        if kind not in ERROR_KINDS:
            raise ValueError("Unknown Gemini error kind")
        if retry_after_seconds is not None and retry_after_seconds < 0:
            raise ValueError("Retry delay cannot be negative")
        super().__init__(message)
        self.kind = kind
        self.retry_after_seconds = retry_after_seconds
        self.detail = sanitize_detail(detail)[:380] if detail else None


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
    def __init__(self, settings: Settings, api_key: str | None = None) -> None:
        from google import genai
        from google.genai import types

        self.model = settings.GEMINI_MODEL
        transport_options = {}
        if getattr(sys, "frozen", False):
            import certifi
            import ssl
            context = ssl.create_default_context(cafile=certifi.where())
            transport_options = {"client_args": {"verify": context}, "async_client_args": {"verify": context}}
        self.client = genai.Client(
            api_key=api_key if api_key is not None else settings.GEMINI_API_KEY.get_secret_value(),
            http_options=types.HttpOptions(timeout=int(settings.REQUEST_TIMEOUT_SECONDS * 1000),
                                           retry_options=types.HttpRetryOptions(attempts=1), **transport_options),
        )

    def generate(self, *, system_prompt: str, task_data: dict[str, Any], images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult:
        from google.genai import types

        schema = RefreshMetadata if refresh else Metadata
        started = time.monotonic()
        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[types.Part.from_text(text=json.dumps(task_data, ensure_ascii=False)),
                          *[types.Part.from_bytes(data=raw, mime_type=mime) for raw, mime in images]],
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt, response_mime_type="application/json",
                    response_json_schema=gemini_json_schema(schema), temperature=0.2, max_output_tokens=4096,
                    thinking_config=types.ThinkingConfig(thinking_level="MINIMAL")),
            )
            feedback = getattr(response, "prompt_feedback", None)
            block = _enum_name(getattr(feedback, "block_reason", None))
            if block and block not in {"BLOCK_REASON_UNSPECIFIED", "UNSPECIFIED", "0"}:
                raise GeminiOutputError("safety")
            candidates = getattr(response, "candidates", None) or []
            finish = _enum_name(getattr(candidates[0], "finish_reason", None)) if candidates else ""
            if finish in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}:
                raise GeminiOutputError("safety")
            if finish == "MAX_TOKENS":
                raise GeminiOutputError("truncated")
            raw_text = response.text
            if not raw_text or not raw_text.strip():
                raise GeminiOutputError("empty")
            try:
                parsed = schema.model_validate_json(raw_text)
            except ValueError:
                raise GeminiOutputError("invalid_json") from None
            usage = getattr(response, "usage_metadata", None)
            return GeminiResult(parsed=parsed, raw_text=raw_text, finish_reason=finish or "STOP",
                                input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
                                output_tokens=getattr(usage, "candidates_token_count", 0) or 0,
                                latency_ms=max(0, int((time.monotonic() - started) * 1000)))
        except Exception as exc:
            raise classify_error(exc) from None


def _enum_name(value: Any) -> str:
    return str(getattr(value, "value", value) or "").rsplit(".", 1)[-1].upper()


def classify_error(exc: Exception) -> GeminiError:
    """Expose only a bounded, redacted provider message, never request/response bodies."""
    from google.genai import errors

    if isinstance(exc, GeminiError):
        return exc
    result = _classify_error(exc)
    if isinstance(exc, errors.APIError):
        code = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", 0)
        code = code if isinstance(code, int) else 0
        status = str(getattr(exc, "status", "") or "UNKNOWN").upper()
        if status not in {"OK", "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND",
                          "ALREADY_EXISTS", "PERMISSION_DENIED", "UNAUTHENTICATED", "RESOURCE_EXHAUSTED",
                          "FAILED_PRECONDITION", "ABORTED", "OUT_OF_RANGE", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS"}:
            status = "UNKNOWN"
        # Do not use str(exc): SDK exception strings can include whole error bodies.
        provider_message = getattr(exc, "message", "")
        message = sanitize_detail(provider_message)[:300] if isinstance(provider_message, str) else ""
        result.detail = f"{code} {status}" + (f": {message}" if message else "")
    else:
        result.detail = type(exc).__name__
    return result


def _classify_error(exc: Exception) -> GeminiError:
    import httpx
    from google.genai import errors

    timeout_types: tuple[type[Exception], ...] = (TimeoutError, httpx.TimeoutException)
    network_types: tuple[type[Exception], ...] = (httpx.TransportError, ConnectionError)
    # google-genai 3.7 uses httpx2; applications can still inject httpx errors.
    try:
        import httpx2
        timeout_types += (httpx2.TimeoutException,)
        network_types += (httpx2.TransportError,)
    except ImportError:
        pass
    if isinstance(exc, timeout_types):
        return GeminiTimeoutError()
    if isinstance(exc, network_types):
        return GeminiServerError()
    if not isinstance(exc, errors.APIError):
        # Programming/SDK misuse errors must not consume additional reservations.
        return GeminiRequestError("bad_request")
    code = getattr(exc, "code", None)
    response = getattr(exc, "response", None)
    code = code or getattr(response, "status_code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    details = getattr(exc, "details", None) or []
    if isinstance(details, dict):
        envelope = details.get("error", details)
        details = envelope.get("details", [envelope]) if isinstance(envelope, dict) else []
    delay = None
    quota_ids: list[str] = []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        value = detail.get("retryDelay", detail.get("retry_delay"))
        try:
            if isinstance(value, dict):
                delay = float(value.get("seconds", 0)) + float(value.get("nanos", 0)) / 1e9
            elif value is not None:
                delay = float(str(value).removesuffix("s"))
        except (ValueError, TypeError):
            pass
        for violation in detail.get("violations", []):
            quota_ids.extend(str(violation.get(k, "")) for k in ("quotaId", "quota_id", "quotaMetric", "quota_metric"))
    headers = getattr(response, "headers", {}) or {}
    try:
        header_delay = float(headers.get("Retry-After", headers.get("retry-after")))
        delay = max(delay or 0, header_delay)
    except (ValueError, TypeError):
        try:
            retry_date = parsedate_to_datetime(headers.get("Retry-After", headers.get("retry-after")))
            if retry_date.tzinfo is not None:
                delay = max(delay or 0, (retry_date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, AttributeError):
            pass
    delay = max(0, delay) if delay is not None else None
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        quota = " ".join(quota_ids).lower().replace("_", "")
        kind = "rate_rpd" if "perday" in quota else "rate_rpm" if "perminute" in quota else "rate_unknown"
        return GeminiRateLimitError(kind, retry_after_seconds=delay)
    if code in {401, 403} or status in {"UNAUTHENTICATED", "PERMISSION_DENIED"}:
        return GeminiRequestError("auth")
    if code == 404 or status == "NOT_FOUND":
        return GeminiRequestError("model_not_found")
    if code == 400 or status == "INVALID_ARGUMENT":
        return GeminiRequestError("bad_request")
    if code == 408 or status == "DEADLINE_EXCEEDED":
        return GeminiTimeoutError()
    if code >= 500:
        return GeminiServerError(retry_after_seconds=delay)
    return GeminiRequestError("bad_request")
