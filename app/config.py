"""Validated environment configuration; secrets never appear in repr/JSON."""
import re
import ipaddress
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import resource_path, user_dir

ROOT_DIR = resource_path("")
MODEL = "gemini-3.1-flash-lite"
UPLOAD_REQUEST_FILES = 20


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=user_dir() / ".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=True)

    GEMINI_API_KEY: SecretStr = Field(default=SecretStr(""), exclude=True, repr=False)
    GEMINI_API_KEYS: SecretStr = Field(default=SecretStr(""), exclude=True, repr=False)
    GEMINI_MODEL: Literal["gemini-3.1-flash-lite"] = MODEL
    GEMINI_PROJECT_LABEL: str = "internal-free-project"
    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = Field(default=8765, ge=1, le=65535)
    APP_SECRET_KEY: SecretStr = Field(default_factory=lambda: SecretStr(secrets.token_urlsafe(48)), exclude=True, repr=False)
    PROVIDER_RPM: int = Field(default=15, gt=0)
    PROVIDER_RPD: int = Field(default=500, gt=0)
    APP_RPM: int = Field(default=12, gt=0)
    APP_RPD: int = Field(default=480, gt=0)
    GEMINI_TPM_LIMIT: int | None = Field(default=None, gt=0)
    QUOTA_TIMEZONE: Literal["America/Los_Angeles"] = "America/Los_Angeles"
    WORKER_CONCURRENCY: Literal[1] = 1
    MIN_REQUEST_INTERVAL_SECONDS: float = Field(default=5, ge=0)
    MAX_ATTEMPTS: int = Field(default=3, ge=1, le=3)
    REQUEST_TIMEOUT_SECONDS: float = Field(default=90, gt=0)
    IMAGE_MAX_SIDE: int = Field(default=1600, gt=0)
    IMAGE_MAX_BYTES: int = Field(default=10485760, gt=0)
    IMAGE_MAX_PIXELS: int = Field(default=40000000, gt=0)
    MAX_IMAGES_PER_PRODUCT: int = Field(default=4, gt=0)
    MAX_FILES_PER_UPLOAD: int = Field(default=100, gt=0, le=100)
    DEFAULT_LANGUAGE: str = "en-US"
    GEMINI_MOCK: bool = False
    DATA_DIR: Path = Path("./data")

    def __init__(self, **values: Any) -> None:
        values.setdefault("_env_file", user_dir() / ".env")
        super().__init__(**values)

    @field_validator("GEMINI_TPM_LIMIT", mode="before")
    @classmethod
    def blank_tpm(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("WORKER_CONCURRENCY", mode="before")
    @classmethod
    def literal_concurrency_from_env(cls, value: Any) -> Any:
        # BaseSettings supplies dotenv/environment scalars as strings. Literal[int]
        # otherwise rejects the documented WORKER_CONCURRENCY=1 configuration.
        return 1 if value == "1" else value

    @model_validator(mode="after")
    def validate_limits(self) -> "Settings":
        if not self.APP_SECRET_KEY.get_secret_value().strip():
            self.APP_SECRET_KEY = SecretStr(secrets.token_urlsafe(48))
        if self.APP_RPM > self.PROVIDER_RPM or self.APP_RPD > self.PROVIDER_RPD:
            raise ValueError("Application quota cannot exceed provider quota")
        self.validate_host(self.APP_HOST)
        if not self.DATA_DIR.is_absolute():
            self.DATA_DIR = user_dir() / self.DATA_DIR
        ZoneInfo(self.QUOTA_TIMEZONE)
        return self

    @staticmethod
    def validate_host(host: str) -> str:
        if host == "localhost":
            return host
        try:
            if ipaddress.ip_address(host).is_loopback:
                return host
        except ValueError:
            pass
        raise ValueError("Ứng dụng chỉ chạy cục bộ. APP_HOST phải là 127.0.0.1, localhost hoặc ::1 (loopback).")

    @property
    def db_path(self) -> Path:
        return self.DATA_DIR / ("mock.sqlite3" if self.GEMINI_MOCK else "app.sqlite3")

    def api_keys(self) -> list[str]:
        values = re.split(r"[,\r\n]+", self.GEMINI_API_KEYS.get_secret_value())
        values.append(self.GEMINI_API_KEY.get_secret_value())
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @property
    def upload_request_files(self) -> int:
        """Fixed request chunk ceiling, reduced to fit smaller selected batches."""
        return min(UPLOAD_REQUEST_FILES, self.MAX_FILES_PER_UPLOAD)

    @property
    def upload_max_bytes(self) -> int:
        """Whole multipart body cap, allowing one MiB of form overhead."""
        return self.IMAGE_MAX_BYTES * self.upload_request_files + 1048576

    @classmethod
    def for_tests(cls, **values: Any) -> "Settings":
        """Explicit test opt-in: no implicit bypass based on process/environment."""
        return cls(_env_file=None, **{"APP_SECRET_KEY": "test-only-secret", **values})


_settings_override: Settings | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return _settings_override if _settings_override is not None else Settings()


def override_settings(settings: Settings | None) -> None:
    """Set/reset process default for CLI/tests; apps retain their own settings."""
    global _settings_override
    _settings_override = settings
    get_settings.cache_clear()
