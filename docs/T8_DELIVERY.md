# T8 delivery: multiple Gemini API keys and per-key failover

## Key selection and quota accounting

Added secret `GEMINI_API_KEYS` with comma/newline parsing, ordered deduplication
and legacy `GEMINI_API_KEY` merge. KeyPool holds one provider client per opaque
`key:` + SHA-256 prefix, or separate fake clients in mock mode; empty mock mode
exposes `key:mock`. RealGeminiClient accepts an explicit key while preserving its
existing constructor. No raw keys enter API JSON, SQLite or audit records.

Reservations use `api_attempts.project_label=key_id`, with the same schema and
BEGIN IMMEDIATE job claim. RPM, RPD, interval and TPM apply separately to each key;
`last_key_index` persists round-robin selection. Disabled keys and active block
deadlines are skipped. All enabled keys exhausted daily returns rpd; other waits
return the earliest key deadline. No keys leaves jobs queued. User caps, queue
pause and the existing global circuit remain global. Snapshot includes per-key
usage/state/suffix and compatible aggregate fields, with limits multiplied by
ready key count. Legacy project-label attempts and external-used adjustment are
charged once to the first current key; user usage includes retired keys.

Rate/auth errors update only that key's persisted state. RPM/unknown quota errors
use Retry-After/backoff; daily quota waits for Pacific midnight; auth disables the
key. Another available key allows a retry after one second, including Test API.
Auth pauses the queue only after all keys are disabled; missing model still pauses
globally. Key errors decrement jobs.attempts during finalization, refunding only
the job retry budget: every API reservation, error outcome and user quota charge
remains recorded. Other errors retain the existing MAX_ATTEMPTS and output retry
rules. Automatic retries additionally stop once total reservations for the job
reach MAX_ATTEMPTS * max(1, current key count), including fast failover, so repeated
key failures cannot retry indefinitely. Consecutive rate_unknown errors open the
global circuit at three times the enabled key count, only after every enabled
key has returned rate_unknown in that streak. Temporarily blocked keys still
count; disabled keys do not. Success or a different error resets the streak and
its persisted key coverage. Test API preserves its terminal failure behavior when
no fallback remains. New keys/reset can release daily-waiting jobs before midnight.

## Administration and startup

The API key admin endpoints now list, replace, ingest, delete and reset individual
keys. Ingest accepts lines/commas, ignores blank lines and # comments, counts
duplicates, and rejects short tokens or embedded whitespace. The Vietnamese UI
has a multiline paste field and a list with suffix, state, usage, delete and reset.
Every mutation is audited with opaque key ids only. Existing admin, session and
CSRF enforcement is preserved; login/auth code was not changed.

Pool membership is protected by an RLock. Reservation and client lookup pin the
same membership, then release the lock before provider IO. A key may be removed
while its existing request finishes safely. Persistence uses the existing secured
temporary-file, fsync and os.replace writer, extended to write GEMINI_API_KEYS and
clear GEMINI_API_KEY in the same atomic replacement. Failed file replacement
preserves both the active pool and the prior file. Reload/ingest can re-enable
disabled keys; explicit reset also removes temporary blocks. Manual/model pauses
are preserved when keys are reset.

Launcher still privately generates APP_SECRET_KEY and offers M for mock on a TTY.
Missing real keys now produce a Vietnamese hint and allow startup, so keys can be
added later through administration. README, .env.example and CONTRACTS describe
the per-key settings, revised signatures, HTTP shapes and retry accounting.

## Verification

All provider tests are offline with fake clients or mocked SDK constructors.
Coverage includes round robin, concurrent reservations, RPM/TPM independence,
429/auth failover, every-key daily exhaustion, reset/reload, state persistence,
legacy merge, ingest counts and atomic writes, in-flight hot swap and secret
absence across API responses, all SQLite tables, audit records and captured logs.

Follow-up targeted queue/pool suite: `81 passed in 30.61s`. Final full suite exited 0 with
`RUN_LIVE_GEMINI=0`:

```text
.venv\Scripts\python.exe -m pytest -q
381 passed, 1 skipped in 108.30s (0:01:48)
```

`git diff --check` and `node --check app/static/admin.js` also passed.

Follow-up regressions verify single-key and multi-key total-attempt caps, including
fast fallback to a ready key; the circuit threshold across different jobs; no
global circuit from one key alone; disabled-key exclusion; and streak/coverage
reset after success or a different failure.

No live Gemini request was made and no real .env contents were read or printed.
The worktree uses an ignored .venv junction to the repository's existing Windows
environment to run the required command; no dependencies were installed or changed.

## Files changed

- Runtime: app/config.py, app/main.py, app/services/key_pool.py,
  app/services/gemini.py, app/services/rate_limiter.py, app/services/queue.py,
  app/routes/admin.py, app/routes/quota.py, app/launcher.py.
- UI/docs: app/static/admin.js, app/templates/admin.html, .env.example, README.md,
  docs/CONTRACTS.md, docs/T8_DELIVERY.md.
- Tests: tests/test_key_pool.py, tests/test_gemini_real.py, tests/test_admin_api.py,
  tests/test_queue.py, tests/test_quota_api.py, tests/test_e2e.py,
  tests/test_launcher.py.
