from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

from app.services import export as exports


def saved_source(settings):
    result = {"id": "offline-export", "format": "xlsx", "filename": "offline-export.xlsx"}
    source = settings.DATA_DIR / "exports" / result["filename"]
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"offline workbook bytes")
    return result


def test_friendly_names_use_local_time_and_preserve_existing_files(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    instant = datetime(2026, 12, 5, 23, 4, 5, tzinfo=timezone.utc)
    clock = SimpleNamespace(now_utc=lambda: instant)
    stem = "noi-dung-san-pham-" + instant.astimezone().strftime("%Y%m%d-%H%M%S")
    directory = tmp_path / "exports"
    directory.mkdir()
    first = directory / (stem + ".xlsx")
    first.write_bytes(b"existing staff file")
    result = saved_source(settings)
    paths = [exports.save_local_export(result, settings=settings, clock=clock) for _ in range(2)]
    assert [p.name for p in paths] == [stem + "-2.xlsx", stem + "-3.xlsx"]
    assert first.read_bytes() == b"existing staff file"
    assert all(p.read_bytes() == b"offline workbook bytes" for p in paths)


def test_simultaneous_exports_reserve_unique_names(settings, fake_clock, tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    result = saved_source(settings)
    with ThreadPoolExecutor(max_workers=3) as executor:
        paths = list(executor.map(lambda _: exports.save_local_export(result, settings=settings, clock=fake_clock), range(3)))
    stem = "noi-dung-san-pham-" + fake_clock.now_utc().astimezone().strftime("%Y%m%d-%H%M%S")
    assert {p.name for p in paths} == {stem + ".xlsx", stem + "-2.xlsx", stem + "-3.xlsx"}
    assert all(p.read_bytes() == b"offline workbook bytes" for p in paths)


def test_open_folder_uses_only_fixed_exports_directory(admin_client, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    monkeypatch.setattr(exports, "os", SimpleNamespace(name="nt", startfile=opened.append))
    response = admin_client.post("/api/exports/open-folder", json={})
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert opened == [str((tmp_path / "exports").resolve())]
    assert (tmp_path / "exports").is_dir()
    assert admin_client.post("/api/exports/open-folder", json={"path": "C:/Windows"}).status_code == 422
    assert len(opened) == 1


def test_open_folder_is_noop_outside_windows(admin_client, tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    monkeypatch.setattr(exports, "os", SimpleNamespace(name="posix"))
    assert admin_client.post("/api/exports/open-folder", json={}).status_code == 200
    assert not (tmp_path / "exports").exists()


def test_open_folder_requires_csrf(client, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    monkeypatch.setattr(exports, "os", SimpleNamespace(name="nt", startfile=opened.append))
    assert client.post("/api/exports/open-folder", json={}).status_code == 403
    assert not opened


def test_open_folder_failure_has_friendly_message(admin_client, tmp_path, monkeypatch):
    def fail(_):
        raise OSError("private filesystem details")
    monkeypatch.setattr(exports, "user_dir", lambda: tmp_path)
    monkeypatch.setattr(exports, "os", SimpleNamespace(name="nt", startfile=fail))
    response = admin_client.post("/api/exports/open-folder", json={})
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "export_folder_failed"
    assert "private filesystem details" not in response.text
