"""Strict static-image decoding and safe private storage."""
import hashlib
import shutil
import sqlite3
import warnings
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import UUID, uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.auth import ApiError
from app.clock import Clock
from app.config import Settings
from app.db import connect, tx_immediate
from app.models import ACTIVE_JOB_STATES, utcnow

INLINE_RAW_LIMIT = 12 * 1024 * 1024


@dataclass(frozen=True)
class ProcessedImage:
    id: str
    original_name: str
    stored_path: str
    processed_path: str
    thumb_path: str
    sha256: str
    mime: str
    width: int
    height: int
    bytes: int


def safe_data_path(relative: str, *, settings: Settings) -> Path:
    root = settings.DATA_DIR.resolve()
    candidate = (root / relative).resolve()
    if Path(relative).is_absolute() or not candidate.is_relative_to(root) or candidate == root:
        raise ApiError(404, "image_not_found", "File not found.")
    return candidate


def _uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError:
        raise ApiError(422, "invalid_image", "Invalid image storage identifier.") from None


def _magic(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if raw.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "WEBP"
    return None


def process_image(raw: bytes, original_name: str, *, settings: Settings) -> ProcessedImage:
    expected = _magic(raw)
    if not raw or len(raw) > settings.IMAGE_MAX_BYTES or expected is None:
        raise ApiError(422, "invalid_image", "Use a static PNG, JPEG or WEBP within the image byte limit.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as probe:
                if probe.format != expected or probe.width * probe.height > settings.IMAGE_MAX_PIXELS:
                    raise ValueError("Image dimensions or format rejected")
                if getattr(probe, "n_frames", 1) != 1:
                    raise ValueError("Animated images are unsupported")
                probe.verify()
            with Image.open(BytesIO(raw)) as source:
                image = ImageOps.exif_transpose(source)
                if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                    rgba = image.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, (240, 240, 240, 255))
                    image = Image.alpha_composite(background, rgba).convert("RGB")
                else:
                    image = image.convert("RGB")
                image.thumbnail((settings.IMAGE_MAX_SIDE, settings.IMAGE_MAX_SIDE), Image.Resampling.LANCZOS)
                # Rebuild pixel storage to discard EXIF, ICC, comments and ancillary metadata.
                image = Image.frombytes("RGB", image.size, image.tobytes())
    except (ValueError, OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise ApiError(422, "invalid_image", "Image is invalid, animated, or exceeds the pixel limit.") from None
    output_format = "PNG" if expected == "PNG" and image.getcolors(maxcolors=256) is not None else "JPEG"
    suffix = ".png" if output_format == "PNG" else ".jpg"
    processed = BytesIO()
    image.save(processed, format=output_format, **({"quality": 90} if output_format == "JPEG" else {}))
    encoded = processed.getvalue()
    thumbnail = image.copy()
    thumbnail.thumbnail((320, 320), Image.Resampling.LANCZOS)
    thumb = BytesIO()
    thumbnail.save(thumb, format="JPEG", quality=90)
    image_id = str(uuid4())
    # Contract has no product_id argument: stage in its own UUID directory, then attach.
    directory = Path("images") / image_id
    paths = [directory / (image_id + "-original." + {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}[expected]),
             directory / (image_id + suffix), directory / (image_id + "-thumb.jpg")]
    folder = safe_data_path(directory.as_posix(), settings=settings)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        for path, data in zip(paths, (raw, encoded, thumb.getvalue())):
            safe_data_path(path.as_posix(), settings=settings).write_bytes(data)
    except BaseException:
        shutil.rmtree(folder)
        raise
    name = original_name.replace("\\", "/").rsplit("/", 1)[-1] or "image"
    return ProcessedImage(image_id, name, *(p.as_posix() for p in paths),
                          hashlib.sha256(encoded).hexdigest(), "image/png" if output_format == "PNG" else "image/jpeg",
                          image.width, image.height, len(encoded))


def attach_image(image: ProcessedImage, product_id: str, *, settings: Settings) -> ProcessedImage:
    destination = Path("images") / _uuid(product_id)
    folder = safe_data_path(destination.as_posix(), settings=settings)
    folder.mkdir(parents=True, exist_ok=True)
    updates: dict[str, str] = {}
    moved: list[tuple[Path, Path]] = []
    try:
        for key in ("stored_path", "processed_path", "thumb_path"):
            previous = safe_data_path(getattr(image, key), settings=settings)
            relative = destination / previous.name
            target = safe_data_path(relative.as_posix(), settings=settings)
            previous.replace(target)
            moved.append((previous, target))
            updates[key] = relative.as_posix()
    except BaseException:
        for previous, target in reversed(moved):
            target.replace(previous)
        raise
    old_folder = safe_data_path(str(Path(image.stored_path).parent), settings=settings)
    if old_folder != folder:
        old_folder.rmdir()
    return replace(image, **updates)


def remove_image_files(image: ProcessedImage | dict[str, Any], *, settings: Settings) -> None:
    for key in ("stored_path", "processed_path", "thumb_path"):
        relative = image[key] if isinstance(image, dict) else getattr(image, key)
        path = safe_data_path(relative, settings=settings)
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass


def delete_product_images(product_id: str, *, settings: Settings) -> None:
    # Also handles images moved by merges whose directory belongs to the source UUID.
    with closing(connect(settings)) as conn:
        rows = conn.execute("SELECT * FROM product_images WHERE product_id=?", (product_id,)).fetchall()
    for row in rows:
        remove_image_files(dict(row), settings=settings)
    folder = safe_data_path("images/" + _uuid(product_id), settings=settings)
    if folder.exists():
        shutil.rmtree(folder)


def validate_inline_images(images: list[tuple[bytes, str]]) -> None:
    if sum(len(raw) for raw, _ in images) > INLINE_RAW_LIMIT:
        raise ApiError(422, "image_limit", "Combined processed images exceed the 12 MiB inline limit.")


def get_owned_image(product_id: str, image_id: str, *, user: dict[str, Any], settings: Settings) -> dict[str, Any]:
    with closing(connect(settings)) as conn:
        row = conn.execute("SELECT i.*, p.owner_id FROM product_images i JOIN products p ON p.id=i.product_id WHERE i.product_id=? AND i.id=?", (product_id, image_id)).fetchone()
    if row is None or (user["role"] != "admin" and row["owner_id"] != user["id"]):
        raise ApiError(404, "image_not_found", "Image not found.")
    return dict(row)


def ensure_images_available(image_rows: Sequence[Mapping[str, Any] | sqlite3.Row], *, settings: Settings) -> None:
    """Enqueue guard; an empty list remains subject to the caller's evidence rules."""
    for row in image_rows:
        image = dict(row)
        if image.get("purged_at") is not None or not safe_data_path(image["processed_path"], settings=settings).is_file():
            raise ApiError(422, "images_required", "Product images were purged or are unavailable; upload images before generating.")


def cleanup_retention(*, settings: Settings, clock: Clock, retention_days: int,
                      active_product_ids: list[str]) -> None:
    """Purge old image payloads/export files, preserving thumbnails and all history."""
    if retention_days < 0:
        raise ValueError("Retention days must be nonnegative")
    cutoff = (clock.now_utc() - timedelta(days=retention_days)).isoformat(timespec="microseconds")
    timestamp = utcnow(clock)
    excluded = set(active_product_ids)
    with tx_immediate(settings=settings) as conn:
        # Recheck persisted jobs under the same lock used by enqueue, including
        # work queued after the worker collected active_product_ids.
        rows = conn.execute("""SELECT i.* FROM product_images i JOIN products p ON p.id=i.product_id
                               WHERE p.updated_at<? AND NOT EXISTS
                               (SELECT 1 FROM jobs j WHERE j.product_id=p.id AND j.state IN (?,?,?,?))""",
                            (cutoff, *ACTIVE_JOB_STATES)).fetchall()
        candidates = [dict(row) for row in rows if row["product_id"] not in excluded]
        conn.executemany("UPDATE product_images SET purged_at=COALESCE(purged_at,?) WHERE id=?",
                         [(timestamp, image["id"]) for image in candidates])
    # Mark first, release the write lock, then remove bytes. New enqueue attempts
    # fail the guard; a failed deletion is retried on the next cleanup run.
    for image in candidates:
        for key in ("stored_path", "processed_path"):
            safe_data_path(image[key], settings=settings).unlink(missing_ok=True)
    with closing(connect(settings)) as conn:
        exports = conn.execute("SELECT id,filename,format FROM exports WHERE created_at<?", (cutoff,)).fetchall()
    for export in exports:
        if export["filename"] == f'{export["id"]}.{export["format"]}':
            safe_data_path("exports/" + export["filename"], settings=settings).unlink(missing_ok=True)
