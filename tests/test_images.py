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


def test_retention_preserves_thumbnails_history_active_work_and_recent_files(settings, db, create_user, fake_clock, tiny_png):
    from dataclasses import asdict
    from datetime import timedelta
    from uuid import uuid4
    from app.models import utcnow
    from app.services.images import cleanup_retention, ensure_images_available

    user = create_user()
    now = utcnow(fake_clock)
    def stored_product(updated_at):
        product_id = str(uuid4())
        db.execute("INSERT INTO products(id,owner_id,created_at,updated_at) VALUES(?,?,?,?)", (product_id, user["id"], now, updated_at))
        image = attach_image(process_image(tiny_png, "history.png", settings=settings), product_id, settings=settings)
        values = asdict(image)
        values["product_id"] = product_id
        db.execute("INSERT INTO product_images(" + ",".join(values) + ") VALUES(" + ",".join("?" for _ in values) + ")", tuple(values.values()))
        return product_id, image

    old_time = (fake_clock.now_utc() - timedelta(days=31)).isoformat(timespec="microseconds")
    boundary = (fake_clock.now_utc() - timedelta(days=30)).isoformat(timespec="microseconds")
    expired_id, expired = stored_product(old_time)
    passed_active_id, passed_active = stored_product(old_time)
    db_active_id, db_active = stored_product(old_time)
    recent_id, recent = stored_product(now)
    boundary_id, edge = stored_product(boundary)
    job_id = str(uuid4())
    db.execute("""INSERT INTO jobs(id,user_id,product_id,mode,state,idempotency_key,input_snapshot_json,created_at,updated_at)
                  VALUES(?,?,?,'generate_all','queued',?,'{}',?,?)""", (job_id, user["id"], db_active_id, job_id, now, now))
    db.execute("""INSERT INTO listing_revisions(id,product_id,revision_no,title,source,created_at)
                  VALUES('history',?,1,'Retained listing','manual',?)""", (expired_id, now))
    db.execute("UPDATE products SET current_revision_id='history' WHERE id=?", (expired_id,))
    db.execute("""INSERT INTO api_attempts(id,user_id,mode,project_label,model,started_at,quota_date)
                  VALUES('retention-attempt',?,'generate_all','test','gemini-3.1-flash-lite',?,'2026-01-01')""", (user["id"], now))
    db.execute("INSERT INTO audit_logs(id,actor_id,action,created_at) VALUES('retention-audit',?,'retained',?)", (user["id"], now))
    attempts_before = [tuple(r) for r in db.execute("SELECT * FROM api_attempts")]
    audit_before = [tuple(r) for r in db.execute("SELECT * FROM audit_logs")]

    exports_dir = settings.DATA_DIR / "exports"
    exports_dir.mkdir()
    export_files = []
    for created_at in (old_time, now):
        export_id = str(uuid4())
        filename = export_id + ".csv"
        (exports_dir / filename).write_bytes(b"history")
        db.execute("INSERT INTO exports(id,user_id,format,filters_json,row_count,filename,created_at) VALUES(?,?,'csv','{}',1,?,?)", (export_id, user["id"], filename, created_at))
        export_files.append(exports_dir / filename)

    cleanup_retention(settings=settings, clock=fake_clock, retention_days=30, active_product_ids=[passed_active_id])
    purged = dict(db.execute("SELECT * FROM product_images WHERE id=?", (expired.id,)).fetchone())
    assert purged["purged_at"] == now
    for key in ("stored_path", "processed_path"):
        assert not (settings.DATA_DIR / getattr(expired, key)).exists()
    assert (settings.DATA_DIR / expired.thumb_path).is_file()
    with pytest.raises(ApiError) as error:
        ensure_images_available([purged], settings=settings)
    assert error.value.status_code == 422 and error.value.detail["code"] == "images_required"
    assert db.execute("SELECT title FROM listing_revisions WHERE id='history'").fetchone()[0] == "Retained listing"
    assert db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 5
    for image in (passed_active, db_active, recent, edge):
        assert (settings.DATA_DIR / image.processed_path).is_file()
        assert db.execute("SELECT purged_at FROM product_images WHERE id=?", (image.id,)).fetchone()[0] is None
    assert not export_files[0].exists() and export_files[1].is_file()
    assert db.execute("SELECT COUNT(*) FROM exports").fetchone()[0] == 2
    assert [tuple(r) for r in db.execute("SELECT * FROM api_attempts")] == attempts_before
    assert [tuple(r) for r in db.execute("SELECT * FROM audit_logs")] == audit_before

    # Time is injected: a row exactly at the boundary becomes eligible later,
    # while a second cleanup keeps an existing purge timestamp unchanged.
    fake_clock.advance(1)
    cleanup_retention(settings=settings, clock=fake_clock, retention_days=30, active_product_ids=[passed_active_id])
    assert db.execute("SELECT purged_at FROM product_images WHERE id=?", (expired.id,)).fetchone()[0] == now
    assert db.execute("SELECT purged_at FROM product_images WHERE id=?", (edge.id,)).fetchone()[0] == utcnow(fake_clock)
    assert (settings.DATA_DIR / edge.thumb_path).is_file()


def test_enqueue_guard_rejects_missing_processed_files(settings, tiny_png):
    from dataclasses import asdict
    from app.services.images import ensure_images_available
    image = process_image(tiny_png, "x.png", settings=settings)
    ensure_images_available([asdict(image)], settings=settings)
    (settings.DATA_DIR / image.processed_path).unlink()
    with pytest.raises(ApiError) as error:
        ensure_images_available([asdict(image)], settings=settings)
    assert error.value.status_code == 422 and error.value.detail["code"] == "images_required"
