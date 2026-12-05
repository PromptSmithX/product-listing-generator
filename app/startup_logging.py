"""UTF-8 desktop diagnostics, including windowed executables without stdio."""
from contextlib import contextmanager
import logging
import os
import re
import sys
import traceback

from pydantic import ValidationError

from app.paths import user_dir
from app.services.gemini import sanitize_detail


def log_path():
    return user_dir() / "data/logs/desktop.log"


def safe_print(message: str, *, error: bool = False) -> None:
    """Launcher also works when called directly, before desktop configures stdio."""
    stream = sys.stderr if error else sys.stdout
    if stream is None:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="replace") as handle:
            handle.write(message + "\n")
        return
    encoding = getattr(stream, "encoding", None) or "utf-8"
    stream.write((message + "\n").encode(encoding, errors="replace").decode(encoding))
    stream.flush()


def redact(text: str, settings=None, tokens=()) -> str:
    secrets = list(tokens)
    for name in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "APP_SECRET_KEY"):
        secrets.extend(re.split(r"[,\r\n]+", os.environ.get(name, "")))
    if settings is not None:
        secrets.extend(settings.api_keys())
        secrets.append(settings.APP_SECRET_KEY.get_secret_value())
    for secret in sorted({value.strip() for value in secrets if value.strip()}, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return sanitize_detail(text)


def exception_detail(exc: BaseException) -> str:
    # Pydantic's normal string representation includes the entire settings input.
    if isinstance(exc, ValidationError):
        detail = str(exc.errors(include_input=False, include_context=False, include_url=False))
    else:
        detail = str(exc)
    frames = traceback.extract_tb(exc.__traceback__)
    location = " -> ".join(f"{frame.filename}:{frame.lineno} ({frame.name})" for frame in frames)
    return f"{type(exc).__name__}: {detail}" + (f"; at {location}" if location else "")


class DiagnosticFormatter(logging.Formatter):
    settings = None
    tokens = ()

    def formatException(self, exc_info):
        return exception_detail(exc_info[1])

    def format(self, record):
        # Do not reuse exception text another handler may have cached verbatim.
        copy = logging.makeLogRecord(record.__dict__)
        copy.exc_text = None
        return redact(super().format(copy), self.settings, self.tokens)


@contextmanager
def desktop_output(*, dev: bool = False, tokens=()):
    """Keep UTF-8 output and a file logger alive until the desktop has shut down."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    original = (sys.stdout, sys.stderr)
    fallback = None
    handler = logging.FileHandler(path, encoding="utf-8", errors="replace")
    formatter = DiagnosticFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    formatter.tokens = tokens
    handler.setFormatter(formatter)
    root = logging.getLogger()
    previous_level = root.level
    try:
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if stream is None:
                if fallback is None:
                    fallback = path.open("a", encoding="utf-8", errors="replace", buffering=1)
                setattr(sys, name, fallback)
            elif hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        root.addHandler(handler)
        root.setLevel(logging.DEBUG if dev else logging.WARNING)
        yield formatter
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)
        handler.close()
        sys.stdout, sys.stderr = original
        if fallback is not None:
            fallback.close()
