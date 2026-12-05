# T9 delivery: local desktop, launch protection and portable paths

## Follow-up: redirected and windowed startup output

Desktop startup now configures existing stdout/stderr as UTF-8 with replacement
errors before parsing arguments or preparing the environment. Missing streams
are directed to `user_dir()/data/logs/desktop.log`, and Python logging also writes
to that UTF-8 file. Standalone launcher output tolerates cp1252 and absent streams.
Startup and server-thread failures record their exception type, sanitized message
and source locations before the friendly dialog. Configured keys, the legacy
secret, launch token and recognized credential patterns are redacted; Pydantic
validation diagnostics omit settings inputs. Source lines and locals are omitted.

Follow-up checks (no real environment file or Gemini calls):

```text
.venv\Scripts\python.exe -m pytest -q
373 passed, 1 skipped, 1 warning in 57.77s

.venv\Scripts\python.exe scripts\verify_windows_startup.py
passed: true; cases: 3; dev_mode: true; non_loopback_rejected: true
```

New regression cases exercise prepare with cp1252 stdout and stdout=None,
desktop.main with redirected and missing streams, UTF-8 file logging, sanitized
failure records before the dialog, and validation errors without secret inputs.

## Desktop and local identity

`python -m app.desktop [--dev] [--port N]` runs .env preparation and migrations,
reserves a loopback socket, starts one `uvicorn.Server` in a background thread,
waits for `/api/health`, then opens a 1400 × 900 pywebview window. Windows selects
Edge WebView2. Dev mode enables webview debugging and debug logs. There is no
browser launch, login prompt or account setup. `start.bat`, `start.sh` and the new
`dev.bat` retain the venv and requirements-hash installation flow.

Migration 004 adds the local admin without changing historical owner/user IDs,
jobs, products or other foreign keys. Existing users remain in the DB. The fixed
local identity can read/edit old products, images, jobs and exports; default
export selection/history now includes all historical owners. Explicit owner
filters remain available. Login/logout routes, credential/session code, login
rate limiting, user administration UI/API and password CLI commands are removed.
Unused historical DB tables remain to preserve existing backups and schema
compatibility. APP_SECRET_KEY is optional and generated in memory when blank.

The desktop acquires worker.lock before starting the server and hands ownership
to lifespan. Closing the window requests server shutdown, joins it, stops/joins
the worker and releases the lock. Window startup failures also clean up. A second
instance displays a Vietnamese message instead of a traceback.

## Request protection and key drop

APP_HOST accepts only loopback/localhost. RequestSecurityMiddleware rejects
unapproved/missing/duplicate Host headers with 400; allowed hosts are
`127.0.0.1:<actual port>`, `localhost:<port>` and `[::1]:<port>`. Every
POST/PUT/PATCH/DELETE needs the per-process random launch token, rendered in
`<meta name="csrf-token">` and sent by shared fetch/XHR code as X-CSRF-Token.
Missing/wrong tokens return 403. Body-size caps, CSP, safe error envelopes and
security headers remain in place.

All pages load a window-level drop handler. `.txt` files are read with
`file.text()` and posted to the existing ingest endpoint; the toast reports added,
duplicate and invalid counts in Vietnamese. The drag overlay ignores pointer
events, and mixed text/image drops still deliver images to the image upload zone.
The header badge counts ready keys, turns red with a visible hint at zero and
refreshes after ingestion and quota polling. Opening a page makes no Gemini call.

## PyInstaller preparation (no build performed)

`app.paths.resource_path(rel)` reads from sys._MEIPASS when frozen and the repo
root otherwise. `user_dir()` chooses the exe's directory when frozen and the repo
root otherwise. Settings, launcher and KeyPool all read/write the same
`user_dir()/.env`; relative DATA_DIR resolves there. Bundled resources include
templates, static files, migrations, prompts and the example configuration.

The runtime dependency is pinned to pywebview 6.2.1, verified against its
[PyPI release](https://pypi.org/project/pywebview/6.2.1/). On a Windows build machine
with Python 3.12+, installed requirements and Edge WebView2 Runtime:

```powershell
.venv\Scripts\python.exe -m pip install PyInstaller
.venv\Scripts\python.exe -m PyInstaller --clean packaging\app.spec
```

The spec selects onedir and windowed mode, includes webview assets/assemblies,
Uvicorn imports and app resources, and uses `app/desktop.py` as the entrypoint.
Expected distributable layout:

```text
dist/ProductListingGenerator/
  ProductListingGenerator.exe
  _internal/
    app/templates/
    app/static/
    app/migrations/
    prompts/
    .env.example
    ...Python, webview and native runtime files...
  .env                         # created at first launch; private, never bundled
  data/                        # created at runtime unless DATA_DIR overrides it
```

Ship the whole onedir folder. Keep it in a writable user folder. The real .env
and user data are excluded from the spec. A packaged executable still needs a
separate build-and-launch verification on the target Windows environment; T9
intentionally does not build an exe.

## Verification

All checks use temporary mock data, FakeGeminiClient or scripted clients. No live
Gemini request was made, and the real .env was not read or printed. The HTTP
smoke explicitly constructs Settings with `_env_file=None`; Windows startup
verification copies the source into an isolated folder with its own sample env.

Full suite, with RUN_LIVE_GEMINI=0:

```text
.venv\Scripts\python.exe -m pytest -q
367 passed, 1 skipped, 1 warning in 55.75s
```

The skip is the opt-in live Gemini test. The warning comes from the installed
FastAPI/OpenTelemetry dependency. Tests cover cookie-free pages/APIs, Host/CSRF
guards, token-authenticated key ingestion, upgrade data preservation, source and
frozen paths, and a real in-process desktop server with webview mocked. Desktop
tests exercise explicit/free ports, dev mode, close/lock release, duplicate
instances and window startup failure. A Node DOM harness exercises text-only,
image-only and mixed drops, overlay, badge refresh, token forwarding and toast.

Mock server smoke (exit 0):

```text
.venv\Scripts\python.exe scripts\mock_server_smoke.py
passed: true; exports: csv/xlsx/json; api_attempts: 2
system_clock_interval_seconds: 6.350997; worker_running: true
Mock server stopped; log has no traceback or secret.
```

Windows scripts with the native window mocked (exit 0):

```text
.venv\Scripts\python.exe scripts\verify_windows_startup.py
passed: true; cases: 3; different_cwd_and_spaces: true
dev_mode: true; non_loopback_rejected: true
```

`git diff --check`, PyInstaller spec syntax parsing and `pip check` also passed.

The startup check runs start.bat/dev.bat from another cwd in a path containing
spaces, verifies .env bootstrap, dependency-hash skip, migrations, desktop/dev
startup and loopback failure. It restores the shared venv's requirements stamp.
Evidence remains under ignored `.pytest_cache/t5-artifacts/` (HTTP smoke) and
`.pytest_cache/t9-artifacts/` (Windows scripts). The native WebView2 window and
OS-origin file dragging were not exercised in these headless checks. POSIX
startup was updated but not executed on this Windows host.

## Files changed

- Runtime: `app/auth.py`, `config.py`, `db.py`, `main.py`, `launcher.py`, `cli.py`,
  `schemas.py`, new `desktop.py`, `paths.py`, migration 004, routes and key/export
  services.
- UI: base/admin templates, common/admin/app scripts, new desktop.js and overlay
  CSS; removed login/forbidden templates and login.js.
- Startup/package/docs: start scripts, dev.bat, requirements.txt, .env.example,
  packaging/app.spec, README, contracts and this report.
- Verification: adapted auth/admin/content/API tests, desktop/path/DOM tests,
  mock_server_smoke.py and verify_windows_startup.py.
