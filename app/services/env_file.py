"""Atomic, private startup configuration writes shared by launcher and key pool."""
import csv
import os
import subprocess
import tempfile
from io import StringIO
from pathlib import Path

from dotenv.parser import parse_stream


def atomic_env_setting(path: Path, name: str, value: str, *, additional: dict[str, str] | None = None) -> None:
    """dotenv single-quote escaping; preserve every unrelated line byte-for-byte."""
    updates = {name: value, **(additional or {})}
    if any(key not in {"GEMINI_API_KEY", "GEMINI_API_KEYS", "GEMINI_MOCK", "APP_SECRET_KEY"} or any(c in text for c in ("\r", "\n", "\x00")) for key, text in updates.items()):
        raise ValueError("Invalid startup setting")
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_bytes().decode("utf-8") if path.exists() else ""
    newline = "\r\n" if "\r\n" in existing else "\n"
    def replacement(key):
        escaped = updates[key].replace("\\", "\\\\").replace("'", "\\'")
        return key + "='" + escaped + "'" + newline
    lines, found = [], set()
    for binding in parse_stream(StringIO(existing)):
        if binding.key in updates:
            if binding.key not in found:
                lines.append(replacement(binding.key))
                found.add(binding.key)
        else:
            lines.append(binding.original.string)
    for key in updates.keys() - found:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines.append(newline)
        lines.append(replacement(key))
    fd, temporary = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            restrict_key_file(Path(temporary))
            handle.write("".join(lines).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def restrict_key_file(path: Path) -> None:
    """Apply owner-only permissions before writing key bytes (including Windows ACLs)."""
    os.chmod(path, 0o600)
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True, creationflags=flags)
            sid = next(csv.reader(StringIO(identity.stdout)))[1]
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"], check=True, capture_output=True, creationflags=flags)
        except (subprocess.SubprocessError, IndexError, StopIteration):
            raise OSError("Unable to secure configuration file") from None
