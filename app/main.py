"""App factory and single-process worker ownership; import requires no secrets."""
import logging
import os
import secrets
from contextlib import closing
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app.auth import ApiError, enforce_csrf, public_user
from app.clock import Clock, SystemClock
from app.config import ROOT_DIR, Settings, get_settings
from app.db import connect, migrate

logger = logging.getLogger(__name__)
LAUNCH_TOKEN = secrets.token_urlsafe(32)
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
}


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}}, headers=SECURITY_HEADERS)


class WorkerFileLock:
    """Nonblocking advisory byte/file lock, held by an open handle until shutdown."""
    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                if self.path.stat().st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


class BodyTooLarge(ApiError):
    def __init__(self) -> None:
        # HTTPException is allowed through FastAPI's body parser; a generic
        # exception would be converted to an unrelated 400 parse failure.
        super().__init__(413, "body_too_large", "Upload exceeds the request size limit.")


class RequestSecurityMiddleware:
    """Guard streamed/chunked body sizes as well as declared Content-Length."""
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        port = (scope.get("server") or (None, request.app.state.settings.APP_PORT))[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        hosts = [value.decode("latin-1").lower() for name, value in scope["headers"] if name.lower() == b"host"]
        if len(hosts) != 1 or hosts[0] not in allowed:
            return await error_response(400, "invalid_host", "Chỉ chấp nhận địa chỉ loopback của ứng dụng.")(scope, receive, send)
        limit = request.app.state.settings.upload_max_bytes
        try:
            declared = request.headers.get("content-length")
            if declared is not None and (int(declared) < 0 or int(declared) > limit):
                return await error_response(413, "body_too_large", "Upload exceeds the request size limit.")(scope, receive, send)
        except ValueError:
            return await error_response(400, "invalid_content_length", "Invalid Content-Length.")(scope, receive, send)
        try:
            enforce_csrf(request)
        except ApiError as exc:
            return await error_response(exc.status_code, exc.detail["code"], exc.detail["message"])(scope, receive, send)
        consumed = 0
        started = False
        completed = False

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > limit:
                    raise BodyTooLarge()
            return message

        async def secure_send(message):
            nonlocal started, completed
            if message["type"] == "http.response.start":
                started = True
                headers = list(message.get("headers", []))
                existing = {name.lower() for name, _ in headers}
                headers.extend((k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items() if k.lower().encode() not in existing)
                message["headers"] = headers
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True
            await send(message)

        try:
            await self.app(scope, limited_receive, secure_send)
        except BodyTooLarge:
            if started:
                if not completed:
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
            else:
                await error_response(413, "body_too_large", "Upload exceeds the request size limit.")(scope, receive, send)
        except Exception as exc:
            # ServerErrorMiddleware rethrows handled exceptions to Uvicorn, which
            # would log raw exception text/tracebacks. Contain them at this boundary.
            logger.error("Unhandled request error (%s)", type(exc).__name__)
            if not started:
                await error_response(500, "internal_error", "An internal error occurred.")(scope, receive, send)
            elif not completed:
                await send({"type": "http.response.body", "body": b"", "more_body": False})


def create_app(settings: Settings | None = None, gemini_client: Any = None, clock: Clock | None = None, start_worker: bool = True, pool=None, worker_lock: WorkerFileLock | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or get_settings()
        Settings.validate_host(app.state.settings.APP_HOST)
        app.state.clock = clock or SystemClock()
        app.state.gemini_client = gemini_client
        app.state.worker = None
        app.state.worker_running = False
        migrate(app.state.settings)
        with closing(connect(app.state.settings)) as conn:
            app.state.local_user = public_user(conn.execute("SELECT * FROM users WHERE username='local'").fetchone())
        from app.services.key_pool import KeyPool
        app.state.key_pool = pool if pool is not None else KeyPool.single(app.state.settings, gemini_client) if gemini_client is not None else KeyPool(app.state.settings)
        # Desktop hands over an already-held lock, closing the check/start race.
        lock = worker_lock or WorkerFileLock(app.state.settings.DATA_DIR / "worker.lock")
        try:
            if start_worker:
                if worker_lock is None and not lock.acquire():
                    logger.error("Worker lock held; refusing to start another worker")
                else:
                    from app.services.queue import start_worker as start_queue_worker
                    try:
                        app.state.worker = start_queue_worker(settings=app.state.settings, gemini_client=gemini_client, pool=app.state.key_pool, clock=app.state.clock)
                        app.state.worker_running = True
                    except NotImplementedError:
                        logger.info("Queue start hook is not implemented yet")
            yield
        finally:
            try:
                if app.state.worker is not None:
                    app.state.worker.stop()
            finally:
                app.state.worker_running = False
                lock.release()

    app = FastAPI(title="Product Listing Generator", lifespan=lifespan, docs_url=None, redoc_url=None)
    # Supplied dependencies are also available to tests that inspect the factory.
    if settings is not None:
        app.state.settings = settings
    app.state.clock = clock or SystemClock()
    app.state.gemini_client = gemini_client
    app.state.csrf_token = LAUNCH_TOKEN
    app.add_middleware(RequestSecurityMiddleware)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if isinstance(exc, ApiError):
            return error_response(exc.status_code, exc.detail["code"], exc.detail["message"])
        return error_response(exc.status_code, f"http_{exc.status_code}", "Request could not be completed.")

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return error_response(422, "validation_error", "Invalid request data.")

    @app.exception_handler(BodyTooLarge)
    async def body_error(request: Request, exc: BodyTooLarge):
        return error_response(413, "body_too_large", "Upload exceeds the request size limit.")

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # Never log exception text/tracebacks: SDK/request exceptions can contain keys.
        logger.error("Unhandled request error (%s)", type(exc).__name__)
        return error_response(500, "internal_error", "An internal error occurred.")

    from app.routes import admin, auth, exports, jobs, pages, products, quota
    for module in (auth, products, jobs, quota, exports, admin, pages):
        app.include_router(module.router)

    @app.get("/api/health")
    def health():
        return {"ok": True, "worker_running": app.state.worker_running}
    app.mount("/static", StaticFiles(directory=str(ROOT_DIR / "app/static"), check_dir=False), name="static")
    return app


app = create_app()
