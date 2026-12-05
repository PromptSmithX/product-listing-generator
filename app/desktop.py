"""Native desktop entrypoint: python -m app.desktop [--dev] [--port N]."""
import argparse
from contextlib import contextmanager
import logging
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from app.config import Settings
from app.db import migrate
from app.launcher import prepare
from app.main import LAUNCH_TOKEN, WorkerFileLock, create_app
from app.startup_logging import desktop_output, exception_detail, redact, safe_print

TITLE = "Product Listing Generator"


class DesktopServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # The GUI owns the main thread and shutdown, including on newer Uvicorn.
        yield

    def install_signal_handlers(self):
        pass


def show_message(message: str) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x40)
    else:
        try:
            from tkinter import Tk, messagebox
            root = Tk()
            root.withdraw()
            try:
                messagebox.showinfo(TITLE, message, parent=root)
            finally:
                root.destroy()
        except Exception:
            safe_print(message, error=True)


def run_desktop(settings: Settings, *, dev: bool = False, port: int | None = None,
                webview_module=None, startup_timeout: float = 30) -> int:
    Settings.validate_host(settings.APP_HOST)
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Port phải nằm trong khoảng 1–65535.")
    lock = WorkerFileLock(settings.DATA_DIR / "worker.lock")
    if not lock.acquire():
        show_message("Ứng dụng đang chạy. Hãy dùng cửa sổ đã mở hoặc đóng ứng dụng đó trước khi mở lại.")
        return 1
    server = None
    thread = None
    sock = None
    try:
        migrate(settings)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Keep this socket reserved through startup; no free-port check/use race.
        sock.bind(("127.0.0.1", port or 0))
        selected_port = sock.getsockname()[1]
        settings.APP_PORT = selected_port
        app = create_app(settings=settings, worker_lock=lock)
        app.state.desktop = True
        config = uvicorn.Config(app, host="127.0.0.1", port=selected_port,
                                log_level="debug" if dev else "warning", access_log=False,
                                log_config=None)
        server = DesktopServer(config)
        failures = []

        def serve():
            try:
                server.run(sockets=[sock])
            except BaseException as exc:
                logging.getLogger(__name__).error("Desktop server failed: %s", redact(exception_detail(exc), settings, (LAUNCH_TOKEN,)))
                failures.append(type(exc).__name__)

        thread = threading.Thread(target=serve, name="desktop-server", daemon=False)
        thread.start()
        url = f"http://127.0.0.1:{selected_port}"
        deadline = time.monotonic() + startup_timeout
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline:
            if not thread.is_alive() or failures:
                raise RuntimeError("Máy chủ cục bộ không khởi động được.")
            if server.started:
                try:
                    with opener.open(url + "/api/health", timeout=.5) as response:
                        if response.status == 200:
                            break
                except (OSError, urllib.error.URLError):
                    pass
            time.sleep(.05)
        else:
            raise RuntimeError("Máy chủ cục bộ khởi động quá lâu.")
        if webview_module is None:
            import webview as webview_module
        window = webview_module.create_window(TITLE, url, width=1400, height=900)

        def closed():
            server.should_exit = True

        window.events.closed += closed
        options = {"debug": dev}
        if os.name == "nt":
            options["gui"] = "edgechromium"
        webview_module.start(**options)
        return 0
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            # Lifespan stops/joins the queue worker before this thread returns.
            thread.join()
        if sock is not None:
            sock.close()
        lock.release()


def main(argv: list[str] | None = None) -> int:
    # Configure before argparse/prepare can write to redirected or absent streams.
    try:
        with desktop_output(tokens=(LAUNCH_TOKEN,)) as diagnostics:
            return desktop_main(argv, diagnostics)
    except OSError:
        show_message("Không thể ghi data/logs/desktop.log. Kiểm tra quyền ghi thư mục ứng dụng.")
        return 1


def desktop_main(argv, diagnostics) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)
    if args.dev:
        logging.getLogger().setLevel(logging.DEBUG)
    try:
        prepare()
        settings = Settings()
        diagnostics.settings = settings
        return run_desktop(settings, dev=args.dev, port=args.port)
    except Exception as exc:
        logging.getLogger(__name__).error("Desktop startup failed: %s", redact(exception_detail(exc), diagnostics.settings, (LAUNCH_TOKEN,)))
        message = "Không thể mở ứng dụng. Kiểm tra quyền ghi thư mục, port và Edge WebView2 Runtime."
        if isinstance(exc, ValueError):
            message = "Kiểm tra .env: APP_HOST phải là loopback (127.0.0.1, localhost, ::1), port và quota phải hợp lệ."
        show_message(message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
