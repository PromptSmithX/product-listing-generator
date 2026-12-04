import pytest
from pydantic import ValidationError

from app.config import ROOT_DIR, Settings, get_settings, override_settings


def test_defaults_and_mock_db(data_dir):
    cfg = Settings.for_tests(DATA_DIR=data_dir)
    assert cfg.GEMINI_MODEL == "gemini-3.1-flash-lite"
    assert cfg.db_path.name == "app.sqlite3"
    assert Settings.for_tests(DATA_DIR=data_dir, GEMINI_MOCK=True).db_path.name == "mock.sqlite3"


@pytest.mark.parametrize("values", [{"APP_RPM": 16}, {"APP_RPD": 501}, {"GEMINI_MODEL": "other"}, {"WORKER_CONCURRENCY": 2}, {"MAX_ATTEMPTS": 4}, {"GEMINI_TPM_LIMIT": 0}, {"QUOTA_TIMEZONE": "UTC"}, {"MAX_FILES_PER_UPLOAD": 101}, {"MAX_FILES_PER_UPLOAD": 0}])
def test_invalid_settings(values):
    with pytest.raises(ValidationError):
        Settings.for_tests(**values)


def test_secret_required_even_when_mock(monkeypatch):
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, GEMINI_MOCK=True)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, APP_SECRET_KEY=" ")


def test_dotenv_exact_keys(tmp_path):
    env_file = tmp_path / "config.env"
    env_file.write_text("APP_SECRET_KEY=local-secret\nGEMINI_MOCK=1\nAPP_RPM=8\nGEMINI_TPM_LIMIT=\n", encoding="utf-8")
    cfg = Settings(_env_file=env_file)
    assert cfg.GEMINI_MOCK and cfg.APP_RPM == 8 and cfg.GEMINI_TPM_LIMIT is None


def test_override_and_secrets_redacted(settings):
    assert get_settings() is settings
    assert get_settings() is get_settings()
    replacement = Settings.for_tests(GEMINI_API_KEY="must-not-leak", _cookie_secure=True)
    override_settings(replacement)
    assert get_settings() is replacement
    assert replacement.cookie_secure
    assert "must-not-leak" not in repr(replacement)
    assert "must-not-leak" not in replacement.model_dump_json()
    override_settings(settings)


def test_delivery_env_example_parses_all_documented_values(tmp_path):
    path = tmp_path / ".env"
    path.write_text((ROOT_DIR / ".env.example").read_text(encoding="utf-8").replace("APP_SECRET_KEY=\n", "APP_SECRET_KEY=explicit-offline-test-secret\n"), encoding="utf-8")
    cfg = Settings(_env_file=path)
    assert cfg.WORKER_CONCURRENCY == 1 and cfg.MAX_FILES_PER_UPLOAD == 100
    assert cfg.upload_request_files == 20
    assert cfg.GEMINI_TPM_LIMIT is None and cfg.GEMINI_MOCK is False


@pytest.mark.parametrize("batch_limit, request_files", [(1, 1), (19, 19), (20, 20), (100, 20)])
def test_upload_selection_and_request_limits_are_separate(batch_limit, request_files):
    cfg = Settings.for_tests(MAX_FILES_PER_UPLOAD=batch_limit)
    assert cfg.MAX_FILES_PER_UPLOAD == batch_limit
    assert cfg.upload_request_files == request_files
    assert cfg.upload_max_bytes == cfg.IMAGE_MAX_BYTES * request_files + 1024 * 1024
