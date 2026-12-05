# Shared implementation contracts

The integrated app implements configuration, DB/migrations, clock, local identity,
content services, a persistent quota-controlled worker, HTTP/UI and administration.
This document records the final service and HTTP boundaries. Historical T1/T2/T3/T4
completion notes below describe the original implementation stages.

## Ownership

| Worker | Files it implements |
| --- | --- |
| T2 engine | `services/gemini.py` (RealGeminiClient/classify_error; preserve protocol, result, errors and fake), `services/rate_limiter.py`, `services/queue.py`, `services/cache.py`, `routes/jobs.py`, `routes/quota.py` |
| T3 content | `services/images.py`, `services/validation.py`, `services/prompts.py`, `services/export.py`, `routes/products.py`, `routes/exports.py` |
| T4 UI/admin | `templates/`, `static/`, `routes/pages.py`, `routes/admin.py` |
| Shared foundation | `config.py`, `db.py`, `clock.py`, `models.py`, `auth.py`, `main.py`, `cli.py`, `routes/auth.py`, migrations, prompt seed files, base tests |

All Python paths above are relative to `app/`. Workers may append uniquely named
schemas to `schemas.py`; preserve existing definitions. A schema change needs a
new numbered migration, never editing an applied migration. T2 may import T3
services by the signatures below; T4 consumes only the public HTTP shapes below.
Every route obtains `settings`, `clock` and shared `key_pool` from
`request.app.state`, not a new Settings instance or its own real client. An optional
injected `gemini_client` is wrapped in a one-id pool for backward-compatible tests.

## Configuration, time, DB and local protection

Settings fields use the **uppercase names** in spec §3, plus `GEMINI_MOCK` and
`DATA_DIR`. `GEMINI_API_KEYS`, legacy `GEMINI_API_KEY` and `APP_SECRET_KEY` are
SecretStr, excluded from serialization; API key fields are also excluded from repr.
`Settings.api_keys()` splits commas/newlines, strips, drops blanks, deduplicates in
order and appends the legacy key if distinct. All RPM/RPD/interval/TPM settings
now apply per key; per-user daily cap remains global. Use `.get_secret_value()` only at the server-side point of use.
`settings.db_path` selects `DATA_DIR/app.sqlite3` or `DATA_DIR/mock.sqlite3`.
Empty `GEMINI_TPM_LIMIT` means None. The model and Pacific timezone are fixed;
concurrency is 1 and maximum total attempts is 3. Quota cannot exceed provider.
`Settings.for_tests(**values)` skips dotenv explicitly. Normal Settings generates
APP_SECRET_KEY when missing/blank; it is a legacy setting, not the launch token.
`get_settings()` is cached; `override_settings(settings_or_none)` clears the cache.
App instances retain explicit settings. `APP_HOST` must be a loopback address or
localhost; non-loopback configuration fails startup with a Vietnamese message.
`paths.resource_path(rel)` uses sys._MEIPASS for frozen resources and the repo root
in source mode. `paths.user_dir()` uses Path(sys.executable).parent when frozen,
the repo root otherwise. Settings reads user_dir()/.env and resolves relative
DATA_DIR there; KeyPool and key-ingest persistence use that same dotenv path.
Templates/static/migrations/prompts resolve from resource_path (ROOT_DIR alias).
Whole request body
cap = IMAGE_MAX_BYTES * settings.upload_request_files + 1 MiB. MAX_FILES_PER_UPLOAD
defaults to 100 and validates 1..100; it limits a selected batch in the UI, which
rejects larger image selections before sending any uploads. The separate fixed
app.config.UPLOAD_REQUEST_FILES constant is 20; settings.upload_request_files is
min(UPLOAD_REQUEST_FILES, MAX_FILES_PER_UPLOAD), always <= the batch limit. The
server enforces this effective chunk per HTTP upload request, and the default body
cap stays 201 MiB (previously ~1 GiB). Page config exposes both non-secret limits as
data-max-files-per-upload and data-upload-request-files body attributes; the UI
uses the latter for chunking. The constant is not an extra environment key. Image limits still apply
individually in T3, and combined inline images have a separate 12 MiB cap.

`Clock` protocol: `now_utc() -> datetime`, `monotonic() -> float`,
`sleep(seconds: float) -> None`. `SystemClock` is real; `FakeClock(now=None)` is
aware UTC and advances both clocks through `.advance(seconds)`/`.sleep(seconds)`.
`utcnow(clock=None) -> str` emits fixed-microsecond ISO-8601 UTC with `+00:00`.
Use it for *all* stored timestamps and `parse_utc(text)` when comparing in Python.
The only local-date column is `api_attempts.quota_date` (`YYYY-MM-DD` Pacific).
Never add a fixed 24 hours to compute a Pacific reset across DST.

`connect(settings=None) -> sqlite3.Connection` is caller-owned (close it with
`contextlib.closing`). Every connection has WAL, foreign_keys=ON,
busy_timeout=5000, Row factory, isolation_level=None. Connections stay on the
thread that creates them; do not share one between worker and HTTP threads.
`tx(conn=None, *, settings=None)` and `tx_immediate(conn=None, *, settings=None)`
are context managers: explicit BEGIN / BEGIN IMMEDIATE, commit on success,
rollback on error, close only their own connections. No nested transactions.
Reserve quota and compare/update current revisions with BEGIN IMMEDIATE. Commit
before network calls. `row_to_dict`/`rows_to_dicts` leave JSON columns as text.

`migrate(settings=None, *, migrations_dir=None) -> list[int]` applies NNN SQL then
optional NNN Python `upgrade(conn, settings)` once per integer version under
explicit transactions. It records `schema_migrations(version,name,applied_at)`.
A pending upgrade on a nonempty existing DB first uses sqlite backup API into
`DATA_DIR/backups/pre-migrate-*.sqlite3`; a failed version rolls back.
`backup(dest: Path|str, settings=None) -> Path` and
`restore(src: Path|str, settings=None) -> None` use sqlite backup API. Restore
requires an integrity-checked application backup and a stopped application;
the CLI takes the worker lock. These low-level helpers copy **DB only** and remain
used by pre-migration snapshots. The CLI `backup --dest DIRECTORY` / `restore
--src DIRECTORY` instead use services.storage backup_bundle/restore_bundle: a
directory with database.sqlite3, images/, exports/, manifest.json (SHA256, format
and mock-mode marker). Both CLI actions require the entire HTTP server stopped
and refuse an occupied worker lock. Bundle restore validates hashes, DB integrity,
foreign keys and mode before staging replacement files; rollback restores prior
directories/DB on a replacement error. SQLite source backups open immutable/read-only
so validation/restore does not create WAL/SHM files in an integrity-checked bundle.
Windows staged copies support extended paths beyond MAX_PATH. Existing backup
destinations and destinations inside images/exports are rejected. .env stays separate.

`create_app(settings=None, gemini_client=None, clock=None, start_worker=True, pool=None)`
defers normal settings validation to lifespan (import/factory construction needs
no .env), migrates before serving, then calls `services.queue.start_worker` only
while holding `DATA_DIR/worker.lock`. Lock contention logs and refuses the second
worker. `.state.worker_running` is false until the hook succeeds; worker `.stop()`
must join before lock release. The implemented hook starts the real sequential
worker; SystemClock scheduling is verified against a real mock Uvicorn server.

Migration 004 inserts a fixed local identity (username `local`, role `admin`,
active=true) idempotently. If an old DB already has that username, its ID is kept
and it becomes admin. Existing users, products, jobs and all foreign keys remain
untouched. `current_user`, `require_user` and `require_admin` return the public
local user from app.state.local_user, without reading cookies. All HTTP lists,
queries, images and exports are visible across historical owners by default;
explicit owner_id filters still work. Legacy DB session/login tables are retained
for compatible restores but unused. Login/logout/user-admin routes and UI, password
CLI commands and login rate limiting have been removed.

`RequestSecurityMiddleware` rejects missing, duplicate or unapproved Host headers
with 400 invalid_host. Approved values are 127.0.0.1:<actual socket port>,
localhost:<port>, [::1]:<port> (case insensitive hostname). It preserves request
body caps, CSP, error sanitization and other security headers. POST/PUT/PATCH/DELETE
always need X-CSRF-Token matching a secrets.token_urlsafe per-process launch token;
missing/wrong token gives 403 csrf_failed, with no exempt login route. Templates
render `<meta name="csrf-token">`; fetch/XHR share the token in memory, never
localStorage. GET /api/auth/me returns the local user and token with no-store.
`ApiError(status_code,code,message)` produces the existing error envelope.

`python -m app.desktop [--dev] [--port N]` bootstraps .env, acquires worker.lock,
migrates, reserves a free 127.0.0.1 socket (or the requested port), starts an
in-process uvicorn.Server in a background thread without signal handlers, waits
for /api/health, and opens pywebview at 1400x900. Windows forces Edge WebView2.
Window close sets should_exit, joins the server, stops/joins the queue worker and
releases the lock. Lock contention shows a friendly Vietnamese message. --dev
sets debug logs and pywebview debug. Browser debugging still works with a single
Uvicorn process on loopback. No executable is built for T9.

Before preparation, desktop.main configures stdout/stderr as UTF-8 with replacement
errors; absent streams and Python logging write to user_dir()/data/logs/desktop.log.
The standalone launcher uses encoding-safe output and the same fallback path.
Startup failures log sanitized exception messages and source locations before the
dialog, excluding Pydantic settings inputs, traceback source lines and locals.
Configured secrets and credential patterns are redacted from the diagnostic file.

All templates load static/desktop.js. Window drag events show a pointer-transparent
overlay; only .txt drops call /api/admin/apikeys/ingest using file.text(). Mixed
image/text drops still upload images in the image zone. The toast is
“Đã thêm N key, bỏ qua M key trùng, K dòng không hợp lệ”. A header badge counts
ready keys, turns red at zero with a visible key-drop hint, and refreshes after
ingest and quota polling. Admin user management and logout UI are absent.

## Storage and state semantics

All application entity IDs are UUID strings, except deterministic seed prompt ID
`general-en-v1`, profile ID `general-en`, integer login-attempt/migration IDs.
`marketplace_profiles` has composite PK `(id,version)` and one active version per
id. `constraints_json` stores the complete ProfileConstraints object including
identity and system_prompt_version; prompt_version_id references an immutable
prompt_versions row. A profile edit inserts a new version, deactivates the old
one, and never mutates a job's snapshot. Prompt version edits and rollbacks
insert new monotonically numbered versions per preset_id. Hashes are SHA256 of
UTF-8 text with normalized LF newlines, as returned by Path.read_text; the base
guardrails hash is stored separately in base_version. Never hardcode prompt text.

Products additionally store `profile_id`, `profile_version`, `language` and
`product_type` (default Auto). `facts_json` is verified user data, not system
instructions. Images: stored_path/processed_path/thumb_path are paths **relative
to DATA_DIR**, never accepted from the browser. `bytes`, `sha256`, width, height
and mime describe the processed image. original_name is display-only basename;
sort_order controls image order in Gemini/cache inputs. Serve only through the
owner-checking image routes below; do not mount DATA_DIR as static files.

`products.current_revision_id` is nullable until a draft exists. Within one write
transaction allocate max(revision_no)+1; `(product_id,revision_no)` is unique.
Revisions contain JSON `tags_json`, `evidence_json`, `warnings_json`, `errors_json`
(hard errors), immutable profile_snapshot_json and optional cache_key. Source is
`gemini|manual|cache|mock`. Output is always a draft or needs_review until a user
explicitly approves; succeeded jobs are never equivalent to approved listings.

Saving manual metadata creates a new revision and invalidates approval. A changed
title marks desc/tags stale unless both were explicitly supplied and confirmed
with `confirm_consistent=true`. Facts/images/profile/language changes create a
new stale draft revision containing prior text (if a current revision exists),
so pending jobs' base_revision_id comparisons fail. Reject input-changing edits
with 409 while a product with no revision has an active job; its NULL base cannot
otherwise distinguish two versions. SKU/display_name-only edits need not stale
content. A refresh takes the exact current title from DB; ignore any model attempt
to return a title. Approval is only of the exact current_revision_id, not stale,
errors=[], complete required metadata; warnings require acknowledged=true.

Workers finalize with a compare of current_revision_id and job.base_revision_id
under BEGIN IMMEDIATE. If changed, preserve generated output in job.result_json
with `superseded=true`, do not change products.current_revision_id, and mark job
needs_review. Canceled in-flight results likewise cannot create a current draft.
Cache lookup is same owner + exact input key + approved nonstale **current**
revision with no hard errors; copy into a new draft (source=cache), never autoapprove.

Job vocabulary (StrEnum names equal values): queued, running, succeeded, failed,
needs_review, retry_wait, waiting_quota, interrupted, canceled. ACTIVE_JOB_STATES
is `(queued,running,retry_wait,waiting_quota)`. JobMode is generate_all,
refresh_from_title, test_api; ApprovalState is draft, needs_review, approved,
rejected; Role is admin, staff. DB CHECK constraints enforce these values.

| From | Permitted automatic transitions |
| --- | --- |
| queued | running after atomic reservation; waiting_quota if daily cap; canceled on cancel |
| running | succeeded, needs_review, failed, retry_wait, waiting_quota, interrupted, canceled |
| retry_wait | queued when retry_at due; canceled |
| waiting_quota | queued when reset/allowance permits and auto_resume_after_reset; canceled |
| succeeded / failed / needs_review / interrupted / canceled | terminal until an explicit action |

Explicit retry of failed/interrupted/needs_review requeues the same job, clears
transient result/error/lease fields, and preserves cumulative attempts. Once
MAX_ATTEMPTS is consumed, return 409; a confirmed new generate action may create a
new job/idempotency key. Retry must also check a newer active job and return 409.
Running cancellation sets discard_result=1 and leaves state running until the
attempt ends, then canceled; never refund a reservation or imply Google canceled.
Pending cancellation sets canceled/finished_at immediately. Startup turns old
running into interrupted; do not automatically retry unknown remote outcomes.
Use lease_until for diagnostics/crash detection, not automatic redispatch.

Partial unique jobs(product_id,mode) covers all ACTIVE_JOB_STATES, regardless of
revision. Unique `(user_id,idempotency_key,product_id,mode)` allows one batch key
for multiple products and deduplicates its replay. `test_api` uses product_id NULL
and its own unique `(user_id,idempotency_key)` partial index. Snapshot fields in
`jobs.input_snapshot_json` are fixed at enqueue, minimum shape:

```json
{"mode":"generate_all","profile":{"id":"general-en","version":1,"constraints":{}},"prompt":{"id":"general-en-v1","version":1,"hash":"sha256","base_version":"sha256","business_text":"private text","system_prompt":"private composed text"},"task_data":{},"images":[{"id":"uuid","processed_path":"images/uuid.jpg","sha256":"sha256","mime":"image/jpeg"}],"cache_key":"sha256","preprocess_version":"1"}
```

`profile.constraints` must contain full ProfileConstraints, not the empty example.
No raw bytes in snapshots. Worker must read those exact image hashes/paths, not
the latest product's images. Snapshot and provider raw_text are never exposed by
public Job serializers. `result_json` may contain metadata, raw_text,
revision_id, source, superseded; public result is the summary below.

Every dispatch (including retry/test/timeout) inserts `api_attempts` before calling
Google and increments jobs.attempts in the same transaction as claiming it.
user_id and mode are nonnull even for Test API. result_code is null while in
flight, then `success|error|discarded|interrupted`; error_code uses GeminiError.kind
or a sanitized local code. quota_date counts reservations forever, even unknown
outcomes. On rate_rpm/rate_rpd/rate_unknown/auth failures, jobs.attempts is
decremented in error finalization, refunding only the job retry budget; the
api_attempts row and user/key quota remain charged. Automatic retries also stop
once the job's total api_attempts reaches MAX_ATTEMPTS * max(1, current key count),
including the fast fallback to another key. Other failures still obey the content
MAX_ATTEMPTS budget. New api_attempts.project_label values are opaque key ids; no schema
migration is needed. Legacy project-label rows count toward the first active key.
Null finished_at never means free quota. Adjustments are nonnegative
integers keyed by Pacific date in app_settings.external_used_adjustment, can only
increase, and are added to tool reservations for allowance. No separate quota
counter table is needed. Existing rows survive restarts and image retention.

Seed app_settings: queue_paused=false, per_user_daily_cap=null, retention_days=30,
auto_resume_after_reset=true, external_used_adjustment={}, circuit_open=false.
T2 may persist backoff_until, consecutive_errors and last_dispatched_user_id as
additional app_settings keys; use JSON values, never API keys. T4 settings API
combines validated Settings quota fields with those runtime rows. Runtime edits
must affect the same app.state.settings instance used by the worker, validate a
replacement Settings before applying; persisted APP_RPM/APP_RPD override defaults
at worker startup without exceeding provider quotas. Record all administrative
mutations in audit_logs.sanitized_details_json (no passwords or key values).

## Service signatures (authoritative)

These service boundaries are implemented and tested together in T5; keep their
signatures compatible when changing an implementation.
`Any` below is JSON-compatible data unless specified otherwise.

```python
# services/gemini.py — synchronous, exactly one request per call
@dataclass(frozen=True)
class GeminiResult:
    parsed: Metadata | RefreshMetadata
    raw_text: str
    finish_reason: str = "STOP"
    input_tokens: int = 100
    output_tokens: int = 100
    latency_ms: int = 10

class GeminiClient(Protocol):
    def generate(self, *, system_prompt: str, task_data: dict[str, Any],
                 images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult: ...

class RealGeminiClient:
    def __init__(self, settings: Settings, api_key: str | None = None) -> None: ...
    def generate(self, *, system_prompt: str, task_data: dict[str, Any],
                 images: list[tuple[bytes, str]], refresh: bool) -> GeminiResult: ...

def classify_error(exc: Exception) -> GeminiError: ...
# GeminiError(kind, message="Gemini request failed.", *, retry_after_seconds=None, detail=None)
# detail: bounded redacted HTTP code + Google status + message excerpt for APIError;
# local exceptions expose their class name only. Never serialize str(provider_error),
# request/response bodies, prompt, image data or structured provider details.
# kind: rate_rpm/rate_rpd/rate_unknown/server/timeout/bad_request/auth/
#       model_not_found/safety/empty/truncated/invalid_json
# Subtypes: GeminiRateLimitError(kind="rate_unknown", *, retry_after_seconds=None),
# GeminiServerError(*, retry_after_seconds=None), GeminiTimeoutError(),
# GeminiRequestError(kind), GeminiOutputError(kind).
# FakeGeminiClient(script=()), .push(*outcomes), .calls = deep-copied call dicts.
# Script is FIFO GeminiResult/Exception; exhausted script falls back to deterministic
# generation. Calls include system_prompt/task_data/images/refresh even on errors.

# services/rate_limiter.py
@dataclass(frozen=True)
class Reservation:
    granted: bool
    attempt_id: str | None = None
    reason: str | None = None
    retry_at: str | None = None
    key_id: str | None = None

def next_reset(now: datetime, timezone_name: str = "America/Los_Angeles") -> datetime: ...
class RateLimiter:
    def __init__(self, *, settings: Settings, clock: Clock, pool: KeyPool | None = None) -> None: ...
    def reserve(self, *, job_id: str, user_id: str, mode: JobMode | str,
                key_ids: list[str] | None = None, estimated_input_tokens: int = 0) -> Reservation: ...
    def snapshot(self, *, user_id: str | None = None, key_ids=None, last4=None) -> dict[str, Any]: ...
# Denial reason paused/circuit/backoff/rpm/rpd/user_cap/tpm/no_keys, retry_at UTC or None.
# reserve defaults key_ids to pool/config for old callers. Worker passes pool.ids().
# Round robin starts after persisted app_settings.last_key_index. Runtime key_state
# maps key_id -> {disabled, reason, blocked_until}; disabled/blocked keys are skipped.
# All enabled keys out of daily quota => rpd; other shortages => earliest per-key
# availability deadline. No keys/all disabled => no_keys; worker leaves job queued.
# Global queue_paused/circuit/backoff and per-user cap still precede dispatch.
# last4 is a callable supplied by the pool, never read from DB.

# services/key_pool.py
# key_id(raw) = "key:" + sha256(raw).hexdigest()[:12]
class KeyPool:
    def __init__(self, settings: Settings, client_factory=None): ...
    def ids(self) -> list[str]: ...
    def client(self, key_id: str) -> GeminiClient: ...
    def last4(self, key_id: str) -> str | None: ...
    def reload(self, keys: list[str]) -> None: ...
    def ingest_text(self, text: str) -> dict[str, int]: ...
    def replace(self, keys: list[str]) -> None: ...
    def remove(self, key_id: str) -> None: ...
    def reset(self, key_id: str) -> None: ...
# client_factory(raw_key) is optional; defaults to one RealGeminiClient per key,
# or one FakeGeminiClient per id in mock mode. Mock with zero configured keys
# exposes key:mock with last4=null. Single injected clients are wrapped in a pool.
# RLock protects membership; selection pins reservation+client lookup only, so
# hot swap does not wait for network IO. In-flight calls retain their old client.
# reload changes memory only; replace/remove/ingest atomically persist the list
# and clear legacy GEMINI_API_KEY together via atomic_env_setting/additional.
# The existing restrictive temporary-file permissions apply before writing bytes.
# Ingest accepts commas/newlines, removes # comments/blanks, rejects tokens <20
# characters or containing whitespace/NUL. Counts added/duplicates/invalid/total.
# Reload/replacement re-enable submitted disabled ids; blocked deadlines survive.
# Ingest re-enables only submitted ids; reset clears both blocked and disabled.
# An auth-induced global pause is cleared when a key becomes enabled again;
# explicit user/model pauses are preserved. No raw keys in DB, audit or JSON.

# services/queue.py
def enqueue_jobs(*, product_ids: list[str], user: dict[str, Any], mode: JobMode | str,
                 idempotency_key: str, settings: Settings, clock: Clock,
                 force: bool = False) -> list[dict[str, Any]]: ...
def cancel_job(job_id: str, *, user: dict[str, Any], settings: Settings,
               clock: Clock) -> dict[str, Any]: ...
def retry_job(job_id: str, *, user: dict[str, Any], settings: Settings,
              clock: Clock) -> dict[str, Any]: ...
class Worker:
    def __init__(self, *, settings: Settings, clock: Clock, pool: KeyPool | None = None,
                 gemini_client: GeminiClient | None = None) -> None: ...
    def run_once(self) -> bool: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
def start_worker(*, settings: Settings, clock: Clock, pool: KeyPool | None = None,
                 gemini_client: GeminiClient | None = None) -> Worker: ...
# run_once progresses at most one dispatch, allows deterministic fake-clock tests;
# enqueue_jobs(mode="test_api", product_ids=[]) creates one productless admin job;
# user role must be admin. Its idempotency_key uses jobs_test_idempotency.
# Snapshot/job mode stays test_api; build_task_data receives generate_all, a
# supported content mode. Worker supplies one deterministic generated 8x8 PNG.
# fair FIFO round robin per user. start_worker chooses fake iff GEMINI_MOCK, unless
# a client is injected. Retry 5s/15s+jitter within max 3 chargeable attempts.
# Rate failures block only their key; auth disables only its key. With another
# usable key, retry_wait for 1s (including test_api), without spending job budget.
# Otherwise preserve waiting_quota/rate retry behavior; test_api fails once when
# no fallback key remains. Model404 pauses globally; auth pauses only if all keys
# are disabled. Automatic retries additionally stop at MAX_ATTEMPTS * current key
# count total reservations per job (minimum one key), preventing endless key errors.
# Consecutive rate_unknown errors open the global circuit at
# CIRCUIT_ERROR_THRESHOLD (3) * enabled key count, only after every enabled key
# has returned rate_unknown during that streak. Temporarily blocked keys remain
# in this denominator; disabled keys are excluded. Success or any other error
# resets consecutive_errors and rate_unknown_keys. Admin circuit reset also
# restarts the streak because consecutive_errors=0 discards previous coverage.
# Safety no retry; parse/truncated at most one controlled retry.
# Once/day retention purge must spare in-flight jobs and current quota audit rows.

# services/cache.py
PREPROCESS_VERSION = "1"
def make_cache_key(*, image_hashes: list[str], facts: dict[str, Any], profile_id: str,
                   profile_version: int, language: str, prompt_hash: str, model: str,
                   mode: str, approved_title: str | None = None,
                   preprocess_version: str = PREPROCESS_VERSION) -> str: ...
def lookup(cache_key: str, *, owner_id: str, settings: Settings) -> dict[str, Any] | None: ...
# Canonical JSON sorted keys, UTF-8, image order preserved; prompt_hash must cover
# composed base+business text, not just the business prompt row hash.

# services/images.py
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
def process_image(raw: bytes, original_name: str, *, settings: Settings) -> ProcessedImage: ...
def validate_inline_images(images: list[tuple[bytes, str]]) -> None: ...
def get_owned_image(product_id: str, image_id: str, *, user: dict[str, Any],
                    settings: Settings) -> dict[str, Any]: ...
# Reject magic/decode mismatch, oversized pixel/byte count, animated files;
# transpose EXIF, remove metadata, RGB/neutral RGBA, no upscale, JPEG90/lossless PNG,
# 320px thumb, UUID filenames. Store only safe relative paths under DATA_DIR.

# services/validation.py
@dataclass(frozen=True)
class ValidationResult:
    metadata: Metadata | RefreshMetadata
    errors: list[str]
    warnings: list[str]
def normalize_text(value: str) -> str: ...
def validate_metadata(metadata: Metadata | RefreshMetadata, profile: ProfileConstraints,
                      *, approved_title: str | None = None) -> ValidationResult: ...
# NFC/whitespace, distinct casefold tags, no blind truncation/padding. Min title
# warning only, max/count/forbidden term/title-char hard errors. No network calls.

# services/prompts.py
def compose_prompt(*, business_prompt: str, profile: ProfileConstraints,
                   marketplace: str, language: str, base_guardrails: str | None = None) -> str: ...
def detect_conflicts(prompt: str, profile: ProfileConstraints) -> list[str]: ...
def build_task_data(*, mode: str, profile: ProfileConstraints, verified_facts: dict[str, Any],
                    language: str, product_type: str = "Auto", approved_title: str | None = None,
                    visual_evidence: Evidence | None = None) -> dict[str, Any]: ...
# Only {{language}}, {{marketplace}}, {{title_max_chars}}, {{tag_target_count}},
# {{tag_max_chars}}, {{description_max_chars}} via literal regex substitution.
# No Jinja/eval. Unknown templates/conflicts raise ApiError(422,"preset_conflict",...).
# build_task_data keys: mode, profile (constraints dict), verified_facts, language,
# product_type, approved_title (refresh only), visual_evidence (if supplied).

# services/export.py
def sanitize_cell(value: str) -> str: ...
def select_export_rows(*, user: dict[str, Any], filters: dict[str, Any],
                       settings: Settings) -> list[dict[str, Any]]: ...
def render_csv(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes: ...
def render_xlsx(rows: list[dict[str, Any]], *, tag_delimiter: str = ", ") -> bytes: ...
def render_json(rows: list[dict[str, Any]]) -> bytes: ...
def preview_export(*, user: dict[str, Any], filters: dict[str, Any], settings: Settings) -> dict[str, Any]: ...
def create_export(*, user: dict[str, Any], filters: dict[str, Any],
                  format: Literal["csv","xlsx","json"], settings: Settings,
                  clock: Clock) -> dict[str, Any]: ...
```

## HTTP conventions and reusable shapes

All JSON is UTF-8, snake_case. Object members below are the exact public keys;
nullable means present with null, not omitted. Request fields marked optional
may be omitted; reject unrecognized JSON request keys. All IDs strings, booleans
JSON bools (not SQLite 0/1), timestamps UTC ISO text, tags/warnings/errors arrays.
GET requests never require CSRF; every unsafe request does. Invalid Host returns
400, missing/wrong launch token 403. Validation 422, unknown resource 404,
version/active-state conflict 409, rate-limit 429; unexpected errors 500 without
tracebacks. All errors are exactly `{"error":{"code":"str","message":"str"}}`.
Do not serialize RequestValidationError input or any request secrets.

Pagination query is `page` (default 1, >=1), `page_size` (default 25, 1..100),
ordered updated_at DESC/id ASC for products, created_at DESC/id ASC otherwise.
List response is `{"items":[T],"total":0,"page":1,"page_size":25}` (total is
filtered count before pagination). Empty item arrays are valid. Mutation success
without an entity is `{"ok":true}` (200); no 204 is used.

`User`:
```json
{"id":"uuid","username":"local","role":"admin","active":true}
```

`Evidence` is exactly product_type, visible_text, design_summary (strings).
`Metadata` is exactly title, description, tags, visual_evidence, needs_review,
warnings. `RefreshMetadata` has description, tags, needs_review, warnings, **no
title/evidence**. All three Pydantic models forbid extras. `ProfileConstraints`:

```json
{"id":"general-en","name":"General Ecommerce (internal defaults)","language":"en-US","title_max_chars":140,"title_min_chars":115,"description_min_chars":100,"description_max_chars":1500,"tag_target_count":13,"tag_max_chars":30,"forbidden_terms":["Official","Officially","Licensed","Authentic","Genuine","Merchandise","Merch"],"title_forbidden_chars":[";",":"],"tag_delimiter":", ","allow_hashtags":false,"description_format":"plain_text","system_prompt_version":1}
```

`Profile` (staff-safe, no prompt text):
```json
{"id":"general-en","version":1,"name":"General Ecommerce (internal defaults)","language":"en-US","constraints":{},"prompt_version_id":"general-en-v1","active":true}
```
`constraints` always contains a complete ProfileConstraints (the `{}` above is
only shorthand). Same full constraints under Revision.profile_snapshot below.

`Image`:
```json
{"id":"uuid","original_name":"design.png","sort_order":0,"mime":"image/jpeg","width":800,"height":800,"bytes":12000,"thumb_url":"/api/products/uuid/images/uuid/thumb","full_url":"/api/products/uuid/images/uuid/full"}
```

`Revision`:
```json
{"id":"uuid","product_id":"uuid","revision_no":1,"title":"Title","description":"Description","tags":["phrase"],"visual_evidence":{"product_type":"Shirt","visible_text":"","design_summary":"Mountain"},"warnings":[],"errors":[],"needs_review":false,"stale":false,"approval_state":"draft","source":"manual","prompt_version_id":"general-en-v1","profile_snapshot":{},"created_at":"2026-12-04T00:00:00.000000+00:00"}
```
No evidence yet is represented by `visual_evidence:null`, not `{}`. Empty DB
evidence_json maps to null. No private prompt/cache keys in this response.

`Job`:
```json
{"id":"uuid","user_id":"uuid","product_id":"uuid","base_revision_id":null,"mode":"generate_all","state":"queued","attempts":0,"retry_at":null,"lease_until":null,"error_code":null,"error_message":null,"discard_result":false,"result":null,"created_at":"2026-12-04T00:00:00.000000+00:00","updated_at":"2026-12-04T00:00:00.000000+00:00","started_at":null,"finished_at":null}
```
product_id nullable for test_api. When result is nonnull it is exactly
`{"revision_id":"uuid or null","source":"gemini|mock|cache","superseded":false}`
(revision_id is a string or actual null; source one enum value). No input_snapshot,
raw provider text, private prompt or key. Client sees current listing via products.

`Product` (same in list/detail):
```json
{"id":"uuid","owner_id":"uuid","sku":"0001","display_name":"design.png","verified_facts":{},"profile_id":"general-en","profile_version":1,"language":"en-US","product_type":"Auto","current_revision_id":null,"current_revision":null,"images":[],"latest_job":null,"created_at":"2026-12-04T00:00:00.000000+00:00","updated_at":"2026-12-04T00:00:00.000000+00:00"}
```
images is Image[], current_revision is Revision|null, latest_job is Job|null.
`verified_facts` is arbitrary JSON object; never substitute it into system text.

## Local identity (T9)

| Method/path | Request | 200 response |
| --- | --- | --- |
| GET /api/auth/me | none | `{"user":User,"csrf_token":"launch token"}` |
| GET /api/health | none | `{"ok":true,"worker_running":true}` |

`User` is the fixed local admin. /me sets Cache-Control: no-store. Login/logout
and /api/admin/users* return 404 when requested with a valid launch token.

## Products (T3)

| Method/path | Request | Success response |
| --- | --- | --- |
| GET /api/profiles | none | `{"items":[Profile]}` active profiles, safe for staff |
| POST /api/products | multipart described below | 201 `{"items":[Product],"errors":[UploadError]}` |
| GET /api/products | pagination + optional `q`, `approval_state`, `job_state`, `owner_id` (admin only) | 200 Product list envelope |
| GET /api/products/{id} | none | 200 Product |
| PATCH /api/products/{id} | JSON described below | 200 Product |
| POST /api/products/merge | `{"product_ids":["uuid","uuid"],"expected_updated_at":{"uuid":"timestamp","other uuid":"timestamp"}}` | 200 Product |
| POST /api/products/{id}/revisions | JSON described below | 201 `{"product":Product,"revision":Revision}` |
| POST /api/products/{id}/approve | `{"revision_id":"uuid","acknowledged":false}` | 200 `{"product":Product,"revision":Revision}` |
| POST /api/products/{id}/refresh | `{"revision_id":"uuid","idempotency_key":"client-generated-uuid","confirm_quota":true}` | 202 `{"items":[Job],"accepted":1}` |
| GET /api/products/{id}/images/{image_id}/thumb | none | 200 image bytes + actual Content-Type |
| GET /api/products/{id}/images/{image_id}/full | none | 200 processed, metadata-stripped image bytes + actual Content-Type |

Declare literal merge/profile routes before dynamic IDs. Image routes require
local access and Cache-Control: private; full serves processed preview,
never arbitrary filenames from a URL. Use FileResponse only after resolving
inside DATA_DIR and comparing image.product_id to product.id.

Upload: repeated `files` parts; required 1..settings.upload_request_files per HTTP
request (min(20, MAX_FILES_PER_UPLOAD)). The UI selected batch can contain up to
MAX_FILES_PER_UPLOAD images (default 100), divided into these requests. Optional form
fields `profile_id` (general-en), `language` (DEFAULT_LANGUAGE), `product_type`
(Auto), `verified_facts` (JSON object string, default `{}`), `sku_map` (JSON object
of exact filename to SKU strings, default `{}`). The server resolves the active
profile version. Each file becomes one independent Product with one image; no
automatic name grouping. Bulk upload allows partial success: decode/stage each file
in a threadpool outside any DB transaction, then insert successful products in one
short write transaction. Return 201 `{"items":[Product],"errors":[UploadError]}`;
items preserve the order of successful input files and errors preserve input order.
An UploadError is exactly `{"index":0,"filename":"bad.png","code":"invalid_image","message":"Safe explanation"}`,
where index is zero-based and filename is a display-only basename. An empty errors
array is present on complete success. When no file succeeds, return 422
`{"error":{"code":"invalid_image","message":"No valid images were uploaded.","errors":[UploadError]}}`;
this batch error is the sole exception to the ordinary two-key error object.
Invalid shared form fields/file-count limits still use ordinary error responses.
A DB failure rolls back all successful rows and cleans their staged files.
Never trust MIME/extension. Original file names are basename
display data only, SKU strings preserve leading zeroes. Folder selection supplies
basename through browser; never create directory paths from uploaded names.

Product PATCH: required `expected_updated_at` (exact Product.updated_at), optional
`sku`, `display_name`, `verified_facts` (replace whole object), `profile_id`,
`language`, `product_type`. Absent means unchanged; null is rejected. If profile_id
changes resolve its active version. Return 409 `version_conflict` if stale, no
partial writes. Invalidate as above for evidence/profile/language/type changes.
No Gemini call. SKU map import uses these PATCHes, no separate import API required.

Merge: 2..MAX_IMAGES_PER_PRODUCT distinct products, same owner, compatible
profile/language, no active jobs; aggregate image count <= limit. Preserve first
product as target, move images in selected order, delete source product rows
only after validating all IDs/version tokens; source products with any revision
or historical job must be rejected with 409 `merge_conflict` (no history loss).
For target with a revision, create a new stale revision. Validate all before
mutation; never merge across owners even for admin. Return updated target Product.

Manual revision body: required `base_revision_id` (string or null); optional
`title`, `description`, `tags`, `confirm_consistent` (default false). Require at
least one metadata field, compare current revision pointer (409 if changed).
Fill omitted fields from current revision or empty values. Validate and save even
with business errors for correction; errors block approval. All title changes
stale desc/tags unless description AND tags supplied and confirm_consistent true.
Refresh helper delegates to T2 enqueue_jobs(mode=refresh_from_title), with a title
and current revision required, confirm_quota true; never accepts title from client.
Error codes: product_not_found, invalid_image, image_limit, version_conflict,
merge_conflict, stale_revision, validation_failed, warnings_unacknowledged.

## Jobs and quota (T2)

POST `/api/jobs` request (max 100 unique product IDs; all validated before enqueue):
```json
{"product_ids":["uuid"],"mode":"generate_all","idempotency_key":"client-uuid","force":false,"confirm_quota":false}
```
mode generate_all/refresh_from_title only; test_api is admin route. Optional force
false, confirm_quota false. force requires confirm_quota=true. A refresh also
requires confirm_quota=true. 202 response `{"items":[Job],"accepted":1}` where
accepted is number of returned jobs, including replays/cache/active dedup. A batch
replay returns existing jobs. If another key targets an already active product and
mode, return that existing active job rather than create another. Unauthorized
IDs => 404; an unsupported/empty selection => 422. Snapshot only on first creation.

GET `/api/jobs`: pagination plus optional `state`, `product_id`, `owner_id` (admin
only) => Job list envelope. Staff results always scope user_id. GET
`/api/jobs/{id}` => Job (useful for admin Test API polling).
POST `/api/jobs/{id}/cancel` with `{}` => 200 Job. POST
`/api/jobs/{id}/retry` with `{"confirm_quota":true}` => 200 Job.
Terminal cancellation can return the unchanged Job. Retry errors 409 for consumed
attempt limit/nonretryable state/another active job or stale base; 422 missing
confirmation. No HTTP handler sleeps or directly calls provider.

GET `/api/quota` => 200 exactly:
```json
{"keys":[{"id":"key:0123456789ab","last4":"abcd","used_today":0,"rpm_used":0,"state":"ready","blocked_until":null}],"model":"gemini-3.1-flash-lite","project_label":"internal-free-project","mock":false,"quota_date":"2026-12-03","timezone":"America/Los_Angeles","provider_rpm":15,"provider_rpd":500,"app_rpm":12,"app_rpd":480,"rpm_used":0,"used_today":0,"external_used_adjustment":0,"remaining_today":480,"tpm_limit":null,"estimated_tokens_last_minute":0,"queue_size":0,"running":0,"queue_paused":false,"circuit_open":false,"backoff_until":null,"next_reset_at":"2026-12-04T08:00:00.000000+00:00","next_reset_pacific":"2026-12-04T00:00:00-08:00","per_user_daily_cap":null,"user_used_today":0,"worker_running":true,"estimate_only":true}
```
Current-key attempts sum into used_today, external separately; remaining sums
max(0, per_key_rpd - key_used - key_external) for ready keys. queue_size counts queued/retry_wait/
waiting_quota (running separate). Per-user usage is caller's, global totals are
visible to staff without exposing other users' job contents. mock badge uses
mock, not guessed key presence. Do not call Google for quota or page polling.
RateLimiter.snapshot supplies this shape except worker_running, appended by route.
T8 adds `keys: [{id,last4,used_today,rpm_used,state,blocked_until}]`. Aggregate
used/rpm/token fields sum current keys; provider/app/TPM limits multiply the per-key
limit by ready (not disabled or temporarily blocked) key count. Remaining sums
nonnegative per-ready-key allowance. Global per-user usage includes retired keys.
Legacy project attempts and the global external adjustment are charged once, to
the first current key. Disabled/blocked states persist across process restarts.

## Export (T3)

`ExportFilters` request object: optional `product_ids` (list[str] or null = all
matching rows across all owners), `include_drafts` (default false), `owner_id`
(optional historical owner filter; null means all). Unknown explicit IDs return
404, not silent omission. Approved-only omits unapproved/stale rows. Including drafts retains
status/warnings, never pretends approval. Preview and export use identical filters.

Export column order: sku, image_filename, title, description, tags, marketplace,
language, status, created_by, updated_at, warnings. marketplace is profile_id;
created_by is owner's username; image_filename first sort_order original_name;
status is approval_state, or `stale` for stale rows. Warnings string joined by
`; ` for CSV/XLSX, array in JSON/preview; tags joined by profile.tag_delimiter for
CSV/XLSX, array for JSON/preview. No host paths, prompt text or keys.

| Method/path | Request | Success response |
| --- | --- | --- |
| POST /api/exports/preview | ExportFilters | 200 `{"columns":["sku","image_filename","title","description","tags","marketplace","language","status","created_by","updated_at","warnings"],"rows":[ExportRow],"row_count":0,"include_drafts":false}` |
| POST /api/exports | `{"format":"csv","filters":ExportFilters}` | 201 Export |
| GET /api/exports | pagination, optional owner_id admin filter | Export list envelope |
| GET /api/exports/{id}/download | none | file bytes; local access across historical owners, attachment filename |

Preview rows at most 5; row_count is full eligible count. ExportRow has exactly
the column keys, tags/warnings arrays, all other values strings. `Export`:
```json
{"id":"uuid","user_id":"uuid","format":"csv","filters":{"product_ids":null,"include_drafts":false,"owner_id":null},"row_count":1,"filename":"uuid.csv","created_at":"2026-12-04T00:00:00.000000+00:00","download_url":"/api/exports/uuid/download"}
```
Filename is generated basename relative to DATA_DIR/exports, never client-supplied.
Empty eligible export => 422 empty_export. Download absent/purged/foreign => 404.
CSV BOM/quote all and formula protection; XLSX explicit text; JSON tags array.

## Administration and HTML (T4)

Every /api/admin route uses Depends(require_admin). All mutations audit actor ID,
action and safe entity/details. Never return password hashes or stored key values.

GET `/api/admin/settings` => exactly:
```json
{"provider_rpm":15,"provider_rpd":500,"app_rpm":12,"app_rpd":480,"gemini_tpm_limit":null,"per_user_daily_cap":null,"retention_days":30,"auto_resume_after_reset":true,"external_used_adjustment":{},"model":"gemini-3.1-flash-lite","mock":false}
```
PATCH same path accepts any subset of app_rpm, app_rpd, gemini_tpm_limit,
per_user_daily_cap, retention_days, auto_resume_after_reset,
external_used_adjustment. It returns full settings shape. Provider limits/model
are read-only (reject extras, not ignore); app caps <= provider, positive numeric
limits; per_user_daily_cap null disables or 1..app_rpd. retention_days null disables
purge, otherwise positive int. TPM null means unknown. External adjustment merges
date->nonnegative int, cannot decrease existing values; malformed dates rejected.
Persist validated runtime rows, apply to worker settings, audit without keys.

POST `/api/admin/queue/pause` with `{}` =>
`{"queue_paused":true,"circuit_open":false}`. POST
`/api/admin/queue/resume` with optional `{"reset_circuit":true}` (default false)
=> `{"queue_paused":false,"circuit_open":false}`; actual circuit remains true if
not explicitly reset. Resume never bypasses rate limits/backoff/provider quota.
POST `/api/admin/test-api` with
`{"idempotency_key":"client-uuid","confirm_quota":true}` => 202
`{"job":Job}`; enqueue a productless test job with a small fixed server-owned
task, reserve through T2, consume one attempt even on failure. No live ping on
opening admin page; poll /api/jobs/{id}. Replays return existing test job.

GET `/api/admin/presets` => `{"items":[Profile]}` including inactive versions.
POST same path with `{"id":"general-en","name":"General Ecommerce","language":"en-US","constraints":ProfileConstraints,"prompt_version_id":"general-en-v1"}`
=> 201 Profile. For existing id allocate next version and deactivate old; for new
id start v1. Reject constraints identity/language inconsistent with outer fields;
missing prompt/conflict =>422. Never mutate snapshots/old profile rows.

GET `/api/admin/prompts` with optional `preset_id` =>
`{"items":[PromptVersion]}` newest version first. PromptVersion exactly:
```json
{"id":"uuid","preset_id":"general-en","version":2,"base_version":"sha256","text":"business text","hash":"sha256","created_by":"uuid or null","created_at":"2026-12-04T00:00:00.000000+00:00"}
```
created_by is actual string/null. POST `/api/admin/prompts` accepts
`{"preset_id":"general-en","text":"business text"}` => 201 PromptVersion;
validate nonempty <=100000 chars, allowed templates/conflicts; save immutable
version. UI reads a selected .txt/.md as text and uses same JSON endpoint (no
unnecessary alternate upload API). POST `/api/admin/prompts/preview` accepts
`{"text":"business text","profile_id":"general-en","profile_version":1}` =>
`{"composed_prompt":"base + substituted business","errors":[],"base_version":"sha256"}`
(200 even with conflict errors for UI preview; saving conflicts returns 422).
POST `/api/admin/prompts/{id}/rollback` with `{}` => 201 new PromptVersion with
old text, next version, same preset; never decrement/rewrite old versions.
Saving/rollback creates prompt history; activating it requires a new profile
version referencing that prompt (explicit POST /admin/presets), no silent changes
to the active profile from a preview/save operation. Test the active preset via
/admin/test-api only after explicit quota confirmation.

GET `/api/admin/apikey` =>
`{"keys":[{"id":"key:0123456789ab","last4":"abcd","state":"ready","used_today":0,"blocked_until":null}],"count":1}`.
State is ready/blocked/disabled; blocked_until is UTC ISO or null. Synthetic mock
counts as one exposed key. No configured real keys => keys=[], count=0.
PUT same path with `{"keys":["server-key-at-least-20-chars", "another-server-key-20-chars"]}`
replaces all keys (empty array clears them), returns the GET shape. No pause or
running-job precondition. Invalid token => 422 invalid_key; write failure => 500
key_write_failed. POST `/api/admin/apikeys/ingest` with `{"text":"one key per line"}`
returns `{"added":1,"duplicates":0,"invalid":0,"total":1}`; total is the number of
configured keys, excluding the synthetic mock. DELETE `/api/admin/apikeys/{key_id}`
removes one key and POST `/api/admin/apikeys/{key_id}/reset` clears its state; both
return the GET shape, unknown id => 404 key_not_found. All require admin+CSRF.
Mutations are audited as apikey.replace/ingest/delete/reset with key ids only;
no raw keys or last4 in audit. Writes preserve unrelated dotenv lines and atomically
set GEMINI_API_KEYS plus an empty GEMINI_API_KEY with restrictive OS access.

GET `/api/admin/audit` pagination + optional `actor_id`, `action` => envelope of:
```json
{"id":"uuid","actor_id":"uuid or null","action":"user.create","entity_id":"uuid or null","details":{},"created_at":"2026-12-04T00:00:00.000000+00:00"}
```
actor_id/entity_id actual string/null, details decoded sanitized_details_json.
Admin export history uses GET /api/exports?owner_id=...; admin jobs/quotas reuse
the T2 endpoints above. Do not create a second quota counting path in admin.

HTML GET `/` (workspace) and `/admin` both work without cookies. /login is removed.
UI gets its launch token from the base template meta or /api/auth/me and loads
/api/profiles for active choices. Local polling
at 2.5 seconds hits /api/products, /api/jobs and /api/quota only. External JS/CSS
under /static, no inline handlers/scripts/styles/CDN; CSP is enforced by T1.

## Validation evidence and implementation notes

T1 tests use only FakeGeminiClient, migrated temporary SQLite and FakeClock.
The shared Windows pytest temp ACL is inaccessible on this host, so conftest
sets a unique base temp inside ignored `.pytest_cache/tmp/` unless a caller
provided --basetemp. This keeps the exact `python -m pytest -q` command usable.
Python 3.14 was available and used; 3.12+ syntax is retained. The factory can be
constructed and started without an APP_SECRET_KEY; T9 generates one if blank.
Backup/restore roundtrip tests cover DB revisions/jobs/quota and, in T5 integration,
CLI bundles including byte-identical image and export directories. Low-level DB
helpers remain database-only; operators stop the server before a bundle snapshot.

## T1 completion report

Platform checked: Windows, Python 3.14.2 in `.venv` created with
`py -3.14 -m venv .venv`. Linux paths and fcntl locking are implemented but were
not run on a Linux host. No real Gemini/network inference calls were made.

Verification:

```text
.venv\Scripts\python.exe -m pytest -q
.................................                                        [100%]
33 passed in 5.38s
```

Fresh DATA_DIR with generated APP_SECRET_KEY and GEMINI_MOCK=1:
`python -m app.cli init-db` exited 0 and applied [1,2]; repeated init-db and migrate
exited 0 with no pending migrations. CLI backup also exited 0. The directory had
mock.sqlite3 and no app.sqlite3. `python -c "from app.main import create_app;
create_app(start_worker=False)"` exited 0 with APP_SECRET_KEY absent. Normal
T9 lifespan permits missing APP_SECRET_KEY. `pip check` reported no broken
requirements; `compileall -q app tests` passed. The installed google-genai accepts
HttpRetryOptions(attempts=1) and MINIMAL thinking config in an offline check.

Exact tested direct dependency pins:

```text
fastapi==0.165.1
uvicorn==0.55.0
jinja2==3.1.6
python-multipart==0.0.34
pydantic==2.14.4
pydantic-settings==2.16.4
python-dotenv==1.2.4
google-genai==3.7.0
Pillow==13.0.0
openpyxl==3.1.5
argon2-cffi==25.1.0
tzdata==2026.6
pytest==9.2.0
httpx==0.29.0
```

Files delivered (35):

```text
requirements.txt
app/__init__.py
app/config.py
app/clock.py
app/db.py
app/migrations/001_init.sql
app/migrations/002_seed.py
app/models.py
app/schemas.py
app/auth.py
app/cli.py
app/main.py
app/routes/auth.py
app/routes/products.py
app/routes/jobs.py
app/routes/quota.py
app/routes/exports.py
app/routes/admin.py
app/routes/pages.py
app/services/gemini.py
app/services/rate_limiter.py
app/services/queue.py
app/services/cache.py
app/services/images.py
app/services/validation.py
app/services/prompts.py
app/services/export.py
prompts/base_guardrails.md
prompts/default.md
tests/conftest.py
tests/test_auth.py
tests/test_db.py
tests/test_config.py
tests/test_fake_gemini.py
docs/CONTRACTS.md
```

Implementation details beyond the plan: lazy factory configuration reconciles
the required no-env import/factory smoke with deferred settings; pytest
uses an ignored per-run temp directory because the shared host temp ACL denied
access. Added products profile/language/type fields and revision errors_json/
cache_key to support the agreed downstream validation/cache/staleness contracts.
T9 removed the constructor-only Secure cookie option. At T1 completion, real Gemini, engine, content endpoints,
UI and administration were reserved for T2/T3/T4; they are now implemented.

### Coordinator addition: reject current revision

POST `/api/products/{id}/reject` accepts `{"revision_id":"uuid","reason":null}`;
reason is optional, nullable, maximum 500 characters. Ownership/admin rules apply.
A non-current revision returns 409 `revision_not_current`. Set the current
revision's approval_state to rejected from draft/needs_review/approved, audit
`listing.reject`, and return `{"product":Product,"revision":Revision}` (200).


### Image retention integration

`images.cleanup_retention(*, settings, clock, retention_days: int, active_product_ids: list[str]) -> None`
is the worker's daily cleanup hook. Migration 003 adds nullable
`product_images.purged_at` (canonical UTC). Old products (`updated_at` strictly
before now minus retention_days) lose original/processed bytes, while thumbnails,
products, revisions, jobs, export records, quota attempts and audit records remain.
Both supplied active IDs and current persisted active jobs are excluded. Cleanup
marks rows under a short write transaction before deleting files and retries
previously marked files on later runs. Export files with old exports.created_at
are deleted; their ordinary download URL then returns 404.

`images.ensure_images_available(image_rows, *, settings) -> None` is the public
queue enqueue guard: any purged row or missing processed file raises
`ApiError(422,"images_required",...)`. It accepts SQLite rows or dicts and does
not replace the queue's existing empty-images/evidence rules. T2/T5 calls it in
`queue._snapshot` before cache lookup/job insertion, including evidence-based
refreshes. Full-image requests check ownership first, then return 410
`image_purged` for marked images; thumbnail requests remain usable.

### Final T5 delivery behavior

Product refresh responses serialize job rows through queue.serialize_job, exactly
like /api/jobs; input snapshots, business/system prompts and raw provider text
never appear in staff responses. Test API maps its task builder input to the
supported generate_all content mode and sends one generated tiny PNG through the
same worker/limiter. API-key changes atomically swap the shared app.state.key_pool;
in-flight requests retain their client. Runtime quota edits affect that limiter immediately.

WORKER_CONCURRENCY accepts dotenv string "1" and still rejects other concurrency
values. The request security middleware contains unexpected exceptions before
Uvicorn can log their text/traceback, emits a generic 500 and keeps CSP/security
headers. It logs only the exception class. A stream that already started is closed
without exposing error text.

start.bat/start.sh enter their own directory, select Python >=3.12, create the
venv and install requirements only when the SHA-256 stamp differs. They run
app.desktop; dev.bat does the same with --dev and never changes GEMINI_MOCK.
app.launcher keeps only prepare/address, bootstraps a restricted .env from the
bundled example without prompts and accepts missing keys. Desktop owns migrations,
port selection and window/server lifecycle. Windows error/normal exit paths pause.

tests/test_e2e.py exercises real HTTP/services without cross-module monkeypatches:
partial uploads/merge/generate/edit/refresh/approve/safe exports/ownership/audit,
immutable prompt/profile snapshots, approved cache reuse, purge guards, 100-product
RPM limits, restart interruption/quota persistence, key rotation/Test API/runtime
limiter and CLI DB+images+exports restore. scripts/mock_server_smoke.py verifies an
actual Uvicorn process and SystemClock worker with >=5s dispatch spacing, then
stops it. scripts/verify_windows_startup.py verifies start.bat from a different cwd
and installation path containing spaces with pywebview mocked (no native window).
tests/live/test_smoke.py is skipped unless RUN_LIVE_GEMINI=1 and GEMINI_API_KEY are
set; it consumes one real reservation/request and has not been run for delivery.
