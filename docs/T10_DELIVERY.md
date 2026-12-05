# T10 delivery: one simple screen for staff

## Follow-up: friendly filenames and opening the folder

Desktop Excel copies now use `noi-dung-san-pham-YYYYMMDD-HHMMSS.xlsx` in local
machine time, with -2, -3 and later suffixes for same-second collisions. Exclusive
file creation protects existing files and concurrent exports. The saved full path
stays in the status line, followed by Mở thư mục; its POST endpoint accepts only
an empty body and opens the fixed app exports directory through os.startfile on
Windows. Other platforms return success without any filesystem/OS action.

Added coverage for local timestamp naming, preserved existing files, concurrent
collisions, fixed-folder invocation, rejected path input, CSRF, non-Windows no-op
and friendly OS errors. The native smoke also checks the friendly filename and
drives the new button, intercepting only the OS open call to avoid launching an
Explorer window during the hidden test. Follow-up checks passed: full suite 353 passed, 1 skipped in 49.95s; HTTP mock
smoke exported two rows with 6.32047s dispatch spacing; real hidden WebView2
verification confirmed the friendly filename, full saved path and folder button.

## Staff workflow

Replaced the admin-style workspace with one Vietnamese page at `/`: an API-key
card, an image card with one product-type field, a large Tạo nội dung button and
result cards. Header contains only the app name and optional MOCK badge. Buttons
use large targets; the layout adapts to narrower windows. Result fields are Tiêu
đề, Mô tả and Từ khóa, each with Sao chép; status is Đang chờ / Đang tạo / Xong /
Lỗi with Thử lại. Product deletion uses a simple confirmation and is disabled
while a job is active. Xem thêm reveals additional cards in groups of 20.

Key file picker and window-level .txt drop use the same ingestion function and
the existing pool logic. Text-only drops stop propagation; mixed key/image drops
still reach the image zone. The key card shows total key count, masked suffix,
friendly state and delete confirmation. Zero keys show the requested red hint.
Daily exhaustion is distinguished from temporary blocks; the requested waiting
message is shown when every enabled key has exhausted its daily allowance.
The existing worker resumes after reset or when a newly added key has allowance.

Image selection and recursive folder drop preserve the selected-batch and HTTP
chunk limits: at most MAX_FILES_PER_UPLOAD selected images, split into requests
of min(20, MAX_FILES_PER_UPLOAD). Each image is one product; partial upload errors
are shown without discarding successful products. Upload never starts generation.
The input defaults to Auto and applies to new uploads and eligible products when
generation starts. Profile is general-en and output language en-US, both hidden.
Generation fetches every product page, skips completed and active products,
includes missing/incomplete/stale/error results and failed/interrupted/canceled
jobs, and enqueues groups of at most 100. It shows batch progress without dialogs.

Removed merge/SKU/review/edit/approve/reject/refresh/facts/profile/language/filter/
sort controls, keyboard shortcuts, complex dialogs and quota header. Removed
admin.html, admin.js, overrides.js and shell.js; forbidden.html was already absent.
`/admin` and all old `/api/admin/*` routes now return 404 with valid launch tokens.
Settings/presets/prompts/queue-control/test-api/audit/overview/admin-export HTTP
controls are removed. Retained product/revision/job/export services and APIs
continue supporting existing data; no DB schema or engine semantics changed.

## Keys and desktop Excel

Moved key endpoints to GET/PUT `/api/keys`, POST `/api/keys/ingest`, DELETE
`/api/keys/{id}` and POST `/api/keys/{id}/reset`. Existing atomic dotenv writer
and private-file permissions moved from the removed admin route module into
`services/env_file.py`; launcher and KeyPool share it. Audit remains sanitized.
Key status adds daily_exhausted per key and all_daily_exhausted for friendly UI
messages without changing the limiter or pool's accounting.

Xuất Excel sends format=xlsx and include_drafts=true with no product-ID filter,
so all products with current content are exported without approval. Desktop sets
a server-rendered flag and requests save_local=true. The server creates its normal
DATA_DIR export, then copies it to `user_dir()/exports/noi-dung-san-pham-YYYYMMDD-HHMMSS.xlsx`, returning
saved_path. The UI keeps the full path visible and selectable, with a Mở thư mục
button. Names use local time and exclusive creation, adding -2, -3, etc. when
a filename exists; internal DB/download filenames remain UUIDs. The destination is
server-chosen; no client filesystem path or JS bridge is accepted. Browser debug
uses the normal immediate attachment download. A local write failure returns a
friendly error while retaining the internal export.

This is the explicit WebView2 fallback: it does not depend on blob URLs or anchor
download behavior. It was verified in an actual hidden pywebview window using
Edge WebView2, including the UI click and the on-disk workbook, not only an HTTP
mock. Copies beside the app remain available independently of internal export
retention; they are user files and should be backed up separately.

## Verification

All checks are offline. No real Gemini call was made and the real `.env` was not
read or printed. TestClient uses temporary data; HTTP smoke explicitly disables
dotenv loading and routes key persistence into its temporary workspace. Native
verification calls run_desktop with explicit mock Settings, bypasses prepare(),
and saves its Excel copy in an isolated app directory.

Full suite using the authorized existing environment at
`D:\tool_gen_tags_des_title\.venv` (no dependency installation):

```text
D:\tool_gen_tags_des_title\.venv\Scripts\python.exe -m pytest -q
353 passed, 1 skipped in 49.95s
```

The skip is the opt-in live test with RUN_LIVE_GEMINI=0. Tests cover the required
screen elements, removed routes/assets, Host 400 and CSRF 403, key ingest/list/
delete/reset/persistence/secrecy, local-save failure, quota reset and the full
TestClient flow: ingest a key, upload two Mug images, finish mock jobs and export
a workbook with two rows containing title/description/tags without approval.
The Node harness covers window text/image/mixed drops, overlay and CSRF, candidate
selection, and recursive directory reads split across multiple readEntries calls.
Existing queue, limiter, cache, image, migration, product and export tests pass.

Updated real-server smoke (exit 0):

```text
D:\tool_gen_tags_des_title\.venv\Scripts\python.exe scripts\mock_server_smoke.py
passed: true; xlsx_rows: 2; api_attempts: 2
system_clock_interval_seconds: 6.32047; worker_running: true
Mock server stopped; log has no traceback or secret.
```

Added and ran native desktop verification (exit 0):

```text
D:\tool_gen_tags_des_title\.venv\Scripts\python.exe scripts\verify_simple_desktop.py
passed: true; renderer: edgechromium; hidden_native_window: true
products: 2; jobs: 2; xlsx_rows: 2; visible_path_confirmed: true
open_folder_button: true
```

The native check drives the real UI image input, generation and Excel button,
checks a second generation click creates no jobs for completed products, reads
the saved workbook and closes the window/server/worker. Orca browser inspection
also confirmed Vietnamese text, cards and successful local-export confirmation;
viewport screenshot was inspected and horizontal overflow was absent. Evidence
is ignored under `.pytest_cache/t10-artifacts/` (native JSON/workbooks and
simple-ui.png) and `.pytest_cache/t5-artifacts/` (HTTP smoke JSON/log/workbook).
Node syntax checks for all remaining scripts and git diff --check passed.

OS-origin file dragging was not manually exercised; event handling and recursive
folder enumeration are covered by the Node harness. No exe was built, and no
Linux/macOS native runtime was tested. Legacy runtime DB settings are preserved
for compatibility; there is no advanced configuration editor in the staff UI.

## Files changed

- UI: base/workspace templates and app/common/desktop scripts and stylesheet;
  removed unused admin/override/shell assets.
- Runtime: pages/keys/export routes, desktop flag, local export helper,
  shared env-file service and updated launcher/KeyPool imports; removed admin.py.
- Tests: replaced admin/UI tests with key and simple workflow coverage, updated
  auth/desktop/key-pool/E2E expectations, retained protection and engine coverage.
- Docs and scripts: Vietnamese three-step README, current HTTP/UI contracts,
  updated mock_server_smoke.py, new verify_simple_desktop.py and this report.
