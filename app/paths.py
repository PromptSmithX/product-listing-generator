"""Separate immutable bundle resources from writable files beside the executable."""
import sys
from pathlib import Path


def resource_path(rel: str | Path) -> Path:
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return root / rel


def user_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
