# T5 integration and delivery — 2026-12-04

Implemented and verified on Windows with Python 3.14, without live Gemini calls.

## Verification

` .venv\Scripts\python.exe -m pytest -q ` exited **0**:

```text
........................... [ 93%]
...................                                                      [100%]
306 passed, 1 skipped in 65.69s (0:01:05)
```

The skipped test is the explicit opt-in live Gemini smoke. `tests/test_e2e.py`
has nine tests using real app routes and content/queue/limiter services, with no
cross-module service monkeypatches. Coverage includes the complete staff workflow,
ownership/admin visibility, formula-safe approved-only exports, immutable queued
prompt/profile versions, approved cache reuse, purged-image rejection including
evidence refresh, 100 uploaded products with rolling RPM and five-second spacing,
restart interruption with persistent quota, actual Worker client rotation and
CLI database/image/export backup/restore. Upload compatibility tests accept the
spec's MAX_FILES_PER_UPLOAD=100, reject 101/0, and check the separate effective
request chunk and body cap for batch limits 1, 19, 20 and 100. The HTTP test rejects
21 files in one request even though the selected-batch limit is 100, and checks
both non-secret limits exposed to the UI.

The actual JavaScript upload function also passed a Node runtime harness: 100
selected images produce five 20-file requests, 101 are rejected before any
request, and a batch limit of 19 accepts 19 in one chunk and rejects 20. Local
evidence is `.pytest_cache/t5-artifacts/upload-ui.json`.

` .venv\Scripts\python.exe scripts\mock_server_smoke.py ` exited **0**. It
started Uvicorn on `127.0.0.1:62531` with a temporary DATA_DIR and GEMINI_MOCK=1,
completed login → partial upload → merge → generate → manual title edit → refresh
→ approve → CSV/XLSX/JSON downloads, checked staff isolation/admin quota/audit,
and stopped the process. The real SystemClock worker made two api_attempts,
**6.296423 seconds apart**; worker_running was true and remaining quota was 478.
Its server log contained no traceback or generated application secret.

An earlier held mock run was also exercised through Orca's embedded browser:
login → upload → Generate All and confirmation → review → approve → export
preview → CSV download. Browser console entries were empty. Screenshots and
machine-readable evidence remain local in ignored `.pytest_cache/t5-artifacts/`:

- `01-login.png`, `02-generate-confirm.png`, `03-review.png`, `04-approved-export.png`
- `mock-smoke.json`, `mock-server.log`
- `start-bat.json`, `start-bat.log`

`scripts/verify_windows_startup.py` exited **0** after executing the actual
start.bat twice in a temporary installation whose path contains spaces, from a
different cwd. Verified initial .env copy/stop, private secret generation,
app.cli migrate, separate mock DB, and interactive create-admin username prompt;
input intentionally ended there. The actual cmd.exe FOR /F address expression
returned `127.0.0.1 8765`. The real repository .env was never created or changed.
Git Bash `bash -n start.sh` exited 0; Linux/macOS execution was not performed.

UTF-8/BOM scan of all tracked and nonignored delivery files passed; git diff
--check passed; ignore rules cover .env/secrets, data, venv, exports and pytest
artifacts. Existing frontend security tests verify safe DOM use and CSP rules.

## Integration bugs found and fixed

1. Queue snapshots skipped the image availability service, so purged images could
   reach cache lookup/job insertion or evidence-only refresh. Enqueue now returns
   422 images_required first.
2. Test API passed test_api to a content builder that supports generate_all and
   refresh_from_title only. The job mode remains test_api while task construction
   uses generate_all, with a tiny generated PNG sent through the normal limiter.
3. Product refresh returned raw database job rows, exposing private prompt/input
   snapshots. It now uses the shared safe Job serializer.
4. Documented WORKER_CONCURRENCY=1 from dotenv was rejected by Literal[int]. It
   now converts the exact string "1" while preserving the concurrency limit.
5. Upload body cap was approximately 1 GiB. MAX_FILES_PER_UPLOAD keeps the spec
   default 100 (allowed 1–100), limiting the selected UI batch; the UI rejects
   selections above it. A separate fixed UPLOAD_REQUEST_FILES=20 caps HTTP chunks,
   reduced automatically for a smaller configured batch. Server file count and
   body cap use that effective chunk, so the default body cap stays 201 MiB.
6. Database-only CLI backups lost private image storage. CLI now uses checked
   offline bundles containing DB, images and exports, with worker-lock exclusion,
   staged restore/rollback and matching-mode validation. Windows staged copies
   handle long paths; immutable SQLite reads avoid mutating bundle WAL/SHM files.
7. Generic request exception handlers still allowed Uvicorn to print exception
   tracebacks. The middleware now contains unexpected errors, returns a generic
   500, and logs only exception classes while keeping security headers.

## Files changed

Runtime: `app/cli.py`, `app/config.py`, `app/db.py`, `app/launcher.py`,
`app/main.py`, `app/routes/pages.py`, `app/routes/products.py`,
`app/services/queue.py`, `app/services/storage.py`, `app/static/app.js`,
`app/templates/base.html`.

Delivery/documentation: `.env.example`, `.gitignore`, `.gitattributes`, `start.bat`, `start.sh`,
`README.md`, `docs/CONTRACTS.md`, this report.

Verification: `tests/test_config.py`, `tests/test_products_api.py`,
`tests/test_e2e.py`, `tests/live/test_smoke.py`,
`scripts/mock_server_smoke.py`, `scripts/verify_windows_startup.py`.

## Remaining limits

No live Gemini request was made, so real model availability, current provider
quota/tier and output quality remain unverified. Quota is a persistent local
estimate, not a provider balance or a distributed limiter. Bundles require the
entire HTTP server stopped; pre-migration/low-level DB backups remain DB-only.
Single-process/single-machine deployment remains required. Linux/macOS has a
launcher and portable code paths but was not runtime-tested here. P1 Title-First
mode C, shared workspace cache, backup UI, throughput reports and verified
marketplace presets remain outside this delivery.
