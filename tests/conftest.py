"""Shared offline fixtures for all workers; no project data or credentials used."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from typing import Callable
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.auth import create_user as insert_user
from app.clock import FakeClock
from app.config import Settings, override_settings
from app.db import connect, migrate
from app.main import create_app
from app.models import Role
from app.services.gemini import FakeGeminiClient

TEST_PASSWORD = "test-password-123"


def pytest_configure(config):
    # Orca Windows accounts may not own another runner's pytest-of-USER temp ACL.
    # Keep each invocation isolated under the already ignored project cache.
    if config.option.basetemp is None:
        parent = Path(__file__).resolve().parent.parent / ".pytest_cache" / "tmp"
        parent.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(parent / uuid4().hex)


@pytest.fixture
def data_dir(tmp_path):
    result = tmp_path / "data"
    result.mkdir()
    return result


@pytest.fixture
def settings(data_dir):
    cfg = Settings.for_tests(DATA_DIR=data_dir, GEMINI_MOCK=True)
    override_settings(cfg)
    yield cfg
    override_settings(None)


@pytest.fixture
def migrated_db(settings):
    migrate(settings)
    return settings.db_path


@pytest.fixture
def db(migrated_db, settings):
    with closing(connect(settings)) as conn:
        yield conn


@pytest.fixture
def fake_clock():
    return FakeClock()


@pytest.fixture
def clock(fake_clock):
    return fake_clock


@pytest.fixture
def fake_gemini():
    return FakeGeminiClient()


@pytest.fixture
def gemini_client(fake_gemini):
    return fake_gemini


@pytest.fixture
def app(settings, fake_clock, fake_gemini):
    return create_app(settings=settings, clock=fake_clock, gemini_client=fake_gemini, start_worker=False)


@pytest.fixture
def client(app):
    with TestClient(app) as result:
        yield result


@pytest.fixture
def create_user(settings, migrated_db, fake_clock):
    def factory(role: Role | str = Role.staff, username: str | None = None, password: str = TEST_PASSWORD):
        return insert_user(username or str(role), password, role, settings=settings, clock=fake_clock)
    return factory


@pytest.fixture
def login():
    def helper(client: TestClient, username: str = "staff", password: str = TEST_PASSWORD) -> str:
        response = client.post("/api/auth/login", json={"username": username, "password": password})
        assert response.status_code == 200, response.text
        return response.json()["csrf_token"]
    return helper


@pytest.fixture
def admin_client(app, create_user, login):
    create_user(Role.admin)
    with TestClient(app) as result:
        token = login(result, "admin")
        result.headers["X-CSRF-Token"] = token
        yield result


@pytest.fixture
def staff_client(app, create_user, login):
    create_user(Role.staff)
    with TestClient(app) as result:
        token = login(result)
        result.headers["X-CSRF-Token"] = token
        yield result


@pytest.fixture
def second_staff_client(app, create_user, login):
    create_user(Role.staff, username="staff2")
    with TestClient(app) as result:
        token = login(result, "staff2")
        result.headers["X-CSRF-Token"] = token
        yield result


def _image_factory(format: str) -> Callable[..., bytes]:
    def factory(size=(8, 8), color=(40, 120, 200), mode="RGB") -> bytes:
        buffer = BytesIO()
        Image.new(mode, size, color).save(buffer, format=format)
        return buffer.getvalue()
    return factory


@pytest.fixture
def png_bytes():
    return _image_factory("PNG")


@pytest.fixture
def jpeg_bytes():
    return _image_factory("JPEG")


@pytest.fixture
def tiny_png(png_bytes):
    return png_bytes()


@pytest.fixture
def tiny_jpeg(jpeg_bytes):
    return jpeg_bytes()
