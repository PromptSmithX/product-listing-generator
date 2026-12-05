"""Shared offline fixtures for all workers; no project data or credentials used."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from typing import Callable
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.clock import FakeClock
from app.config import Settings, override_settings
from app.db import connect, migrate, tx_immediate
from app.main import create_app
from app.models import Role, utcnow
from app.services.gemini import FakeGeminiClient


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
    with TestClient(app, base_url="http://127.0.0.1:8765") as result:
        yield result


@pytest.fixture
def create_user(settings, migrated_db, fake_clock):
    def factory(role: Role | str = Role.staff, username: str | None = None):
        person = {"id": str(uuid4()), "username": username or str(role), "role": Role(role).value, "active": True}
        with tx_immediate(settings=settings) as conn:
            conn.execute("INSERT INTO users(id,username,password_hash,role,active,created_at) VALUES(?,?,'!',?,1,?)", (person["id"], person["username"], person["role"], utcnow(fake_clock)))
        return person
    return factory


@pytest.fixture
def launch_token():
    def helper(client: TestClient) -> str:
        response = client.get("/api/auth/me")
        assert response.status_code == 200, response.text
        return response.json()["csrf_token"]
    return helper


@pytest.fixture
def admin_client(app, launch_token):
    with TestClient(app, base_url="http://127.0.0.1:8765") as result:
        token = launch_token(result)
        result.headers["X-CSRF-Token"] = token
        yield result


@pytest.fixture
def staff_client(app, launch_token):
    with TestClient(app, base_url="http://127.0.0.1:8765") as result:
        token = launch_token(result)
        result.headers["X-CSRF-Token"] = token
        yield result


@pytest.fixture
def second_staff_client(app, launch_token):
    with TestClient(app, base_url="http://127.0.0.1:8765") as result:
        token = launch_token(result)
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
