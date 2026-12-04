"""T3 owns local image decoding, safe storage and authorized retrieval."""
from dataclasses import dataclass
from typing import Any
from app.config import Settings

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


def process_image(raw: bytes, original_name: str, *, settings: Settings) -> ProcessedImage:
    """Validate PNG/JPEG/WEBP magic+decode, bytes/pixels, reject animation; EXIF
    transpose/strip, composite RGBA neutral gray, RGB, resize <= IMAGE_MAX_SIDE
    without upscaling, JPEG q90 or lossless PNG, 320px thumbnail. UUID storage paths
    relative to DATA_DIR; hash and dimensions refer to processed bytes.
    """
    raise NotImplementedError


def validate_inline_images(images: list[tuple[bytes, str]]) -> None:
    """Reject combined raw bytes over 12 MiB; never silently use Files API."""
    raise NotImplementedError


def get_owned_image(product_id: str, image_id: str, *, user: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Return row only for product owner/admin; absent and foreign IDs both 404."""
    raise NotImplementedError
