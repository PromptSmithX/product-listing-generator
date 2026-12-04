from io import BytesIO
import hashlib

import pytest
from PIL import Image, PngImagePlugin

from app.auth import ApiError
from app.services.images import (INLINE_RAW_LIMIT, attach_image, delete_product_images,
                                 process_image, safe_data_path, validate_inline_images)


def read_processed(result, settings):
    return Image.open(settings.DATA_DIR / result.processed_path)


@pytest.mark.parametrize("raw", [b"", b"not-an-image", b"\x89PNG\r\n\x1a\ninvalid", b"\xff\xd8\xffjunk", b"GIF89ajunk"])
def test_wrong_magic_or_broken_decode(settings, raw):
    with pytest.raises(ApiError) as error:
        process_image(raw, "good.png", settings=settings)
    assert error.value.status_code == 422
    assert not (settings.DATA_DIR / "images").exists()


def test_extension_and_filename_not_trusted(settings, tiny_png):
    result = process_image(tiny_png, "../../bad\\=formula.exe", settings=settings)
    assert result.original_name == "=formula.exe"
    assert not result.processed_path.startswith(("/", ".."))
    assert result.mime == "image/png"
    assert hashlib.sha256((settings.DATA_DIR / result.processed_path).read_bytes()).hexdigest() == result.sha256


def test_bytes_pixels_and_bomb_rejected(settings, png_bytes, monkeypatch):
    settings.IMAGE_MAX_BYTES = 10
    with pytest.raises(ApiError):
        process_image(png_bytes(), "x.png", settings=settings)
    settings.IMAGE_MAX_BYTES = 100000
    settings.IMAGE_MAX_PIXELS = 10
    with pytest.raises(ApiError):
        process_image(png_bytes(), "x.png", settings=settings)
    settings.IMAGE_MAX_PIXELS = 100000
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 20)
    with pytest.raises(ApiError):
        process_image(png_bytes(size=(8, 8)), "x.png", settings=settings)


@pytest.mark.parametrize("format", ["GIF", "PNG", "WEBP"])
def test_animation_rejected(settings, format):
    output = BytesIO()
    Image.new("RGB", (8, 8), "red").save(output, format=format, save_all=True,
                                          append_images=[Image.new("RGB", (8, 8), "blue")], duration=100, loop=0)
    with pytest.raises(ApiError):
        process_image(output.getvalue(), "static.png", settings=settings)


@pytest.mark.parametrize("mode,color", [("RGBA", (255, 0, 0, 0)), ("LA", (0, 0)), ("P", 0)])
def test_transparency_composite(settings, mode, color):
    source = Image.new(mode, (8, 8), color)
    if mode == "P":
        source.info["transparency"] = 0
    output = BytesIO()
    source.save(output, format="PNG")
    result = process_image(output.getvalue(), "x.png", settings=settings)
    with read_processed(result, settings) as image:
        assert image.mode == "RGB"
        assert image.getpixel((0, 0)) == (240, 240, 240)
        assert "transparency" not in image.info


def test_exif_orientation_no_upscale_and_no_metadata(settings):
    source = Image.new("RGB", (20, 10), "red")
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "secret description"
    output = BytesIO()
    source.save(output, format="JPEG", exif=exif, icc_profile=b"private-icc")
    result = process_image(output.getvalue(), "camera.jpg", settings=settings)
    assert (result.width, result.height) == (10, 20)
    with read_processed(result, settings) as image:
        assert not image.getexif()
        assert "icc_profile" not in image.info
    with Image.open(settings.DATA_DIR / result.thumb_path) as thumb:
        assert thumb.size == (10, 20)
        assert not thumb.getexif()


def test_resize_and_png_comments_removed(settings):
    settings.IMAGE_MAX_SIDE = 640
    source = Image.new("RGB", (1200, 600), "white")
    info = PngImagePlugin.PngInfo()
    info.add_text("secret", "private")
    output = BytesIO()
    source.save(output, format="PNG", pnginfo=info)
    result = process_image(output.getvalue(), "text.png", settings=settings)
    assert (result.width, result.height) == (640, 320)
    with read_processed(result, settings) as image:
        assert not image.info
    with Image.open(settings.DATA_DIR / result.thumb_path) as image:
        assert image.size == (320, 160)


def test_attach_and_purge(settings, migrated_db, tiny_png):
    from uuid import uuid4
    result = process_image(tiny_png, "x.png", settings=settings)
    product_id = str(uuid4())
    result = attach_image(result, product_id, settings=settings)
    assert result.processed_path.startswith(f"images/{product_id}/")
    delete_product_images(product_id, settings=settings)
    assert not (settings.DATA_DIR / "images" / product_id).exists()
    with pytest.raises(ApiError):
        safe_data_path("../outside", settings=settings)


def test_inline_total_limit():
    validate_inline_images([(b"x" * INLINE_RAW_LIMIT, "image/png")])
    with pytest.raises(ApiError, match="12 MiB"):
        validate_inline_images([(b"x" * INLINE_RAW_LIMIT, "image/png"), (b"x", "image/png")])


def test_static_webp_decodes_and_strips_metadata(settings):
    output = BytesIO()
    exif = Image.Exif()
    exif[270] = "private description"
    Image.new("RGB", (12, 8), "blue").save(output, format="WEBP", exif=exif)
    result = process_image(output.getvalue(), "wrong.jpeg", settings=settings)
    assert result.mime == "image/jpeg"
    with read_processed(result, settings) as image:
        assert not image.getexif()
        assert image.size == (12, 8)
