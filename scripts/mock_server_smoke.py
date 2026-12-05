"""Real Uvicorn/SystemClock smoke. Offline only; --hold keeps it for UI inspection.

Run from the repo root with its venv Python. Temporary data and evidence stay in
.pytest_cache/t5-artifacts. The child server is always stopped on exit.
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import closing
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
from PIL import Image
from openpyxl import load_workbook

# Executing scripts/foo.py makes scripts/, rather than the repo, sys.path[0].
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.db import connect, migrate
from app.models import parse_utc


def ok(response, status=200):
    assert response.status_code == status, f"HTTP {response.status_code} at {response.request.url.path}"
    return response.json()


def launch_token(client):
    result = ok(client.get("/api/auth/me"))
    assert result["user"]["username"] == "local"
    assert not client.cookies
    client.headers["X-CSRF-Token"] = result["csrf_token"]


def wait_job(client, job_id):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        job = ok(client.get(f"/api/jobs/{job_id}"))
        if job["state"] not in {"queued", "running", "retry_wait", "waiting_quota"}:
            assert job["state"] in {"succeeded", "needs_review"}, job["error_code"]
            return job
        time.sleep(.2)
    raise AssertionError("SystemClock worker did not finish in 35 seconds")


def serve():
    # Explicitly ignore repository .env: the smoke uses only its isolated env.
    import uvicorn
    from app.main import create_app
    settings = Settings(_env_file=None)
    app = create_app(settings=settings)
    app.state.env_path = settings.DATA_DIR / "smoke.env"
    app.state.desktop = True
    # Keep the desktop fallback copy inside this isolated smoke workspace.
    from app.services import export as export_service
    export_service.user_dir = lambda: settings.DATA_DIR / "desktop-app"
    uvicorn.run(app, host="127.0.0.1", port=settings.APP_PORT, workers=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hold", action="store_true")
    args = parser.parse_args()
    artifacts = ROOT / ".pytest_cache/t5-artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    stop_file = artifacts / "stop-mock-server"
    stop_file.unlink(missing_ok=True)
    data = artifacts / ("server-" + uuid4().hex[:8])
    env = {**os.environ, "GEMINI_MOCK": "1", "DATA_DIR": str(data), "APP_SECRET_KEY": secrets.token_urlsafe(48), "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "", "APP_HOST": "127.0.0.1",
           "MIN_REQUEST_INTERVAL_SECONDS": "5", "APP_RPM": "12", "APP_RPD": "480", "GEMINI_TPM_LIMIT": ""}
    settings = Settings(_env_file=None, **{key: env[key] for key in ("GEMINI_MOCK", "DATA_DIR", "APP_SECRET_KEY", "GEMINI_API_KEY", "GEMINI_API_KEYS", "APP_HOST", "MIN_REQUEST_INTERVAL_SECONDS", "APP_RPM", "APP_RPD", "GEMINI_TPM_LIMIT")})
    migrate(settings)
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env["APP_PORT"] = str(port)
    url = f"http://127.0.0.1:{port}"
    image = BytesIO()
    Image.new("RGB", (32, 32), (40, 120, 200)).save(image, "PNG")
    (artifacts / "upload.png").write_bytes(image.getvalue())
    log_path = artifacts / "mock-server.log"
    with log_path.open("w", encoding="utf-8") as log:
        child = subprocess.Popen([sys.executable, "-c", "from scripts.mock_server_smoke import serve; serve()"], cwd=ROOT, env=env, stdout=log, stderr=log,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            with httpx.Client(base_url=url, timeout=15, trust_env=False) as staff:
                for _ in range(80):
                    assert child.poll() is None, "Uvicorn stopped during startup"
                    try:
                        if staff.get("/").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(.1)
                else:
                    raise AssertionError("Uvicorn readiness timeout")
                assert staff.get("/", headers={"Host": "evil.example:" + str(port)}).status_code == 400
                assert staff.post("/api/keys/ingest", json={"text": "offline-smoke-key-1234567890"}).status_code == 403
                launch_token(staff)
                assert staff.get("/admin").status_code == 404
                assert ok(staff.get("/api/health"))["worker_running"]
                ingested = ok(staff.post("/api/keys/ingest", json={"text": "offline-smoke-key-1234567890"}))
                assert ingested["added"] == 1
                result = ok(staff.post("/api/products", data={"product_type": "Mug", "language": "en-US", "profile_id": "general-en"}, files=[
                    ("files", ("front.png", image.getvalue(), "image/png")),
                    ("files", ("invalid.png", b"invalid", "image/png")),
                    ("files", ("back.png", image.getvalue(), "image/png")),
                ]), 201)
                assert len(result["items"]) == 2 and len(result["errors"]) == 1
                assert all(p["product_type"] == "Mug" for p in result["items"])
                jobs = ok(staff.post("/api/jobs", json={"product_ids": [p["id"] for p in result["items"]], "idempotency_key": "staff-generate"}), 202)["items"]
                for job in jobs:
                    wait_job(staff, job["id"])
                export = ok(staff.post("/api/exports", json={"format": "xlsx", "filters": {"include_drafts": True}, "save_local": True}), 201)
                assert export["row_count"] == 2
                download = staff.get(export["download_url"])
                assert download.status_code == 200
                saved_path = Path(export["saved_path"])
                assert saved_path.parent == data / "desktop-app" / "exports"
                assert saved_path.read_bytes() == download.content
                book = load_workbook(BytesIO(download.content))
                rows = list(book.active.values)
                assert len(rows) == 3
                for row in rows[1:]:
                    record = dict(zip(rows[0], row))
                    assert record["title"] and record["description"] and record["tags"]
                    assert record["status"] in {"draft", "needs_review"}
                book.close()
                quota = ok(staff.get("/api/quota"))
                assert quota["used_today"] == 2 and quota["remaining_today"] == 478
                with closing(connect(settings)) as conn:
                    times = [parse_utc(row[0]) for row in conn.execute("SELECT started_at FROM api_attempts ORDER BY started_at")]
                interval = (times[1] - times[0]).total_seconds()
                assert interval >= 5, "SystemClock limiter dispatched too quickly"
                evidence = {"passed": True, "url": url, "data_dir": str(data), "exports": ["xlsx"], "xlsx_rows": 2, "saved_path": str(saved_path), "api_attempts": 2, "system_clock_interval_seconds": interval,
                            "worker_running": quota["worker_running"], "log": str(log_path)}
                (artifacts / "mock-smoke.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
                print(json.dumps(evidence), flush=True)
                if args.hold:
                    print(f"Server held for browser inspection; create {stop_file} to stop (10 minute limit).", flush=True)
                    deadline = time.monotonic() + 600
                    while not stop_file.exists() and time.monotonic() < deadline:
                        time.sleep(.5)
        finally:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    text = log_path.read_text(encoding="utf-8")
    assert "Traceback" not in text and env["APP_SECRET_KEY"] not in text
    print("Mock server stopped; log has no traceback or secret.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
