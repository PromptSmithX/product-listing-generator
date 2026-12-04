# Implementation Plan (shared by all workers)

Source of truth: PRODUCT_LISTING_GENERATOR_SPEC.md. Default business prompt: derived from system_prompt_title_v2.md (owner decision: v2 is the default prompt; drop its items/id I/O contract and OUTPUT section; default profile title_max_chars=140).

# Thiết kế kỹ thuật (tham chiếu cho các worker)

## Stack & dependencies (pin trong requirements.txt sau khi cài & test)
fastapi, uvicorn, jinja2, python-multipart, pydantic v2, pydantic-settings, python-dotenv, google-genai, Pillow, openpyxl, argon2-cffi, tzdata, pytest, httpx (TestClient). DB: `sqlite3` stdlib + migration runner tự viết (không SQLAlchemy cho nhẹ). Frontend: Jinja2 + vanilla JS + CSS, không build step, không CDN (an toàn LAN/offline).

## Cấu trúc
```
app/
  main.py          lifespan: load settings, migrate check, start worker thread (process file-lock data/worker.lock), mount static, routes
  config.py        pydantic-settings từ .env (đúng các khóa spec §3 + GEMINI_MOCK=0); validate APP_RPM≤PROVIDER_RPM, APP_RPD≤PROVIDER_RPD, secret key bắt buộc
  db.py            connect() (WAL, foreign_keys, busy_timeout=5000, row_factory), tx_immediate() context, migrate(), backup()
  migrations/      001_init.sql (đủ bảng §9 + exports, idempotency, schema_migrations, indexes + partial unique index active job per product/mode), 002_seed.py (base preset + profile seed)
  models.py        dataclass/row helpers + state enums (JobState, ApprovalState)
  schemas.py       Pydantic: Evidence, Metadata, RefreshMetadata (extra=forbid), API request/response models, ProfileConstraints
  auth.py          argon2id hash, session token random 32B → lưu sha256 (sessions.id_hash), cookie HttpOnly SameSite=Lax (Secure khi HTTPS), CSRF token per session gửi qua header X-CSRF-Token cho mọi POST/PATCH/DELETE; deps require_user / require_admin; login rate-limit đơn giản
  cli.py           init-db, migrate, create-admin (getpass, không mật khẩu mặc định), reset-password, backup, restore
  routes/          auth.py, products.py, jobs.py, exports.py, quota.py, admin.py, pages.py (HTML)
  services/
    gemini.py      GeminiClient protocol; RealGeminiClient (google-genai, HttpRetryOptions attempts=1, timeout, structured output theo spec §7, thinking MINIMAL, temp 0.2) ; FakeGeminiClient (mock mode + tests, có thể lập trình lỗi). classify_error() → rate_rpm / rate_rpd / rate_unknown / server / timeout / bad_request / auth / model_not_found / safety / empty / truncated / invalid_json
    prompts.py     compose(base_guardrails + business prompt đã substitute whitelist {{language}},{{marketplace}},{{title_max_chars}},{{tag_target_count}},{{tag_max_chars}},{{description_max_chars}}) bằng regex (không Jinja); detect_conflicts(prompt, profile) (heuristic số ký tự / số tag > giới hạn profile → lỗi preset); build task_data JSON (không gửi path, tên nhân viên)
    rate_limiter.py reserve() trong BEGIN IMMEDIATE: check paused/circuit/backoff_until, RPD theo (project_label, model, Pacific date) + external adjustment + per-user cap, rolling 60s RPM, min interval 5s, TPM nếu cấu hình; insert api_attempts + claim job (lease) cùng transaction. next_reset() theo ZoneInfo lịch (DST-safe). Clock injectable cho test
    queue.py       Worker thread: vòng lặp → promote retry_wait/waiting_quota đến hạn → chọn job FIFO round-robin theo user → reserve → gọi Gemini ngoài transaction → finalize. Xử lý lỗi đúng bảng §8 (Retry-After, pause toàn cục, backoff 5s/15s + jitter, tối đa 3 attempts, circuit breaker sau N lỗi liên tiếp, 401/403/404 pause, safety không retry, parse/truncate 1 retry). Startup: job `running` → `interrupted` (không tự gửi lại). Cancel in-flight → giữ attempt, đánh dấu discard. Kết quả chỉ áp dụng nếu product.current_revision_id == job.base_revision_id, nếu không lưu vào job như superseded. run_once() cho test. Retention purge hằng ngày
    images.py      magic bytes + Pillow verify, chặn ảnh động, IMAGE_MAX_BYTES/PIXELS (Image.MAX_IMAGE_PIXELS), EXIF transpose + strip, RGBA composite nền xám trung tính, resize cạnh dài ≤1600 không upscale, JPEG q90 (PNG nếu ảnh gốc PNG ít màu/chữ), thumbnail 320px, UUID filename, sha256 bản xử lý; tổng inline ≤12MB
    validation.py  NFC + whitespace normalize, dedupe tag case-insensitive, bỏ '#' nếu profile không cho, check length title/desc/tag, tag count, forbidden terms (word-boundary), ký tự cấm trong title (`;` `:` theo v2 – cấu hình được), heuristic ngôn ngữ (ASCII ratio cho en). Trả errors (chặn approve) & warnings; không cắt/tự thêm
    cache.py       cache_key = sha256(canonical JSON: hash ảnh theo thứ tự, facts, profile version, language, prompt hash, model, mode, approved_title, PREPROCESS_VERSION); lookup chỉ revision approved, cùng owner
    export.py      CSV (UTF-8 BOM, csv.QUOTE_ALL RFC4180), XLSX (openpyxl, cell data_type 's'), JSON (tags array); chống formula injection (prefix `'` khi bắt đầu = + - @ tab CR LF sau strip); mặc định approved-only, tùy chọn draft kèm cột status; lưu lịch sử exports; preview 5 dòng
  templates/       base.html, login.html, workspace.html, admin.html (UI tiếng Việt)
  static/          app.css, app.js (workspace), admin.js — chỉ dùng textContent/createElement, không innerHTML với dữ liệu
prompts/
  base_guardrails.md  guardrails + GENERATE_ALL / REFRESH_FROM_TITLE workflow từ spec §6 (luôn đi kèm, admin không sửa)
  default.md          business prompt mặc định = v2 đã chỉnh: bỏ dòng I/O `{"items":...}` và mục OUTPUT; đổi "current title là nguồn duy nhất" → ảnh + facts là nguồn sự thật, title người dùng (nếu có) là dữ liệu; thay "115–140" bằng `{{title_max_chars}}`-aware text; giữ FORMAT/FIDELITY/STYLE; thêm đoạn ngắn hướng description/tags bám title; khi nêu IP → thêm warning rà soát IP
tests/ ; .env.example ; .gitignore ; requirements.txt ; start.bat ; README.md
```

## Seed mặc định
- Profile `general-en` v1 theo spec §6 nhưng `title_max_chars=140`, thêm `title_min_chars=115` (chỉ warning), `forbidden_terms=["Official","Officially","Licensed","Authentic","Genuine","Merchandise","Merch"]`, `title_forbidden_chars=[";",":"]`, `tag_delimiter=", "`, `allow_hashtags=false`.
- Prompt version 1 từ `prompts/default.md`. Admin import `.txt/.md`, preview prompt đã compose, lưu version mới, rollback (tạo version mới trỏ text cũ), test 1 ảnh (qua limiter, tính quota).

## Luồng chính
- **Upload**: drag-drop / chọn nhiều file / chọn folder (`webkitdirectory`); mỗi file = 1 product; chọn nhiều → "Gộp thành một sản phẩm" (≤ MAX_IMAGES_PER_PRODUCT). Import SKU: dán/CSV `filename,sku`, hoặc sửa inline.
- **Generate Selected/All** → POST /api/jobs (idempotency key từ client + partial unique index) → snapshot prompt+profile vào input_snapshot_json → cache hit tạo draft `source=cache` không tốn request (force regenerate cần xác nhận).
- **Edit title** → revision mới, desc/tags `stale`, approval invalidated → nút "Tạo lại Description & Tags" (Mode B, 1 request, backend giữ title từ DB).
- **Approve**: chỉ revision hiện hành, không stale, không lỗi cứng; có warning → checkbox xác nhận.
- **Copy** từng trường / tất cả (navigator.clipboard, text thuần). **Export** CSV/XLSX/JSON + preview.
- **Header**: model, RPM, used/limit hôm nay, queue size, reset time (giờ máy người dùng + Pacific), badge "MOCK MODE" nếu GEMINI_MOCK=1 (mock dùng DB riêng `data/mock.sqlite3` để không trộn dữ liệu). Poll local 2.5s, không gọi model khi xem/sửa/reload.
- **Admin**: tổng quan quota/queue/lỗi gần đây/job theo user; pause/resume/reset circuit; tài khoản (tạo, khóa, reset mật khẩu); presets/prompt; cài đặt (APP_RPM/RPD ≤ provider, per-user cap, external-used adjustment chỉ tăng + audit, retention days, auto-resume sau reset); API key: hiển thị đã cấu hình/4 ký tự cuối, cập nhật ghi atomic vào `.env` trên host (không lưu DB, không trả về browser); Test API; lịch sử export; audit log.
- Endpoints đúng bảng §10 + bổ sung: /api/products/merge, /api/products/{id}/images/{img}/thumb|full (kiểm quyền), /api/products/{id}/refresh, /api/exports/preview, /api/admin/users|settings|audit|apikey.

## P1 (không dựng nút giả, ghi rõ trong README)
Title-First Mode C, cache chia sẻ workspace, backup UI, báo cáo throughput, preset sàn đã xác minh. Per-user cap & round-robin cơ bản vẫn làm vì rẻ.

## Kiểm thử (pytest, FakeGeminiClient, DB tạm, clock giả — không tiêu quota)
test_auth (login/logout, CSRF, role, không đọc chéo user), test_images (magic bytes sai, bomb, ảnh động, EXIF, RGBA), test_prompts (substitute whitelist, không eval, conflict detect), test_validation, test_rate_limiter (RPM 12 + interval 5s, RPD 480 → waiting_quota job 481, persist qua restart, reset Pacific + DST, external adjustment), test_queue (1 ảnh = 1 attempt; gộp 3 ảnh = 1 request; 100 job không vượt RPM; double click không duplicate; refresh giữ title & đúng 1 attempt; job cũ không overwrite; crash → interrupted; 429/503/timeout/400/401/404/safety/invalid JSON; cancel in-flight; prompt injection text chỉ là data trong task_data), test_cache, test_presets (snapshot), test_export (BOM, multiline, formula injection, approved only, XLSX text), test_security (XSS: template autoescape + không innerHTML), test_backup_restore. Tùy chọn `tests/live/test_smoke.py` chỉ chạy khi `RUN_LIVE_GEMINI=1` + key.

## Verification (Claude làm sau T5 merge, trên main)
1. `pytest -q` toàn bộ pass trên main.
2. Chạy app `GEMINI_MOCK=1`: init-db, create-admin, mở http://127.0.0.1:8765 (có thể dùng `orca` browser để screenshot), thử upload → generate → edit title → refresh → approve → export CSV/XLSX/JSON, admin pause/resume, quota tăng đúng.
3. Báo cáo user: kết quả từng task + số vòng review, chưa gọi Gemini live (không có key), nền tảng đã test = Windows 11 + Python đã dùng, giới hạn còn lại.
