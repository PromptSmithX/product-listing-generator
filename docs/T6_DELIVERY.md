# T6 delivery: Gemini schema, diagnostics and first-run startup

## Provider request fix (offline evidence)

Selected `GenerateContentConfig.response_json_schema=gemini_json_schema(model)`.
The adapter still validates every returned JSON string with the original strict
`Metadata` / `RefreshMetadata` Pydantic model (`extra="forbid"`), including nested
`Evidence`. The wire schema recursively drops annotation `title` and both
`additionalProperties` spellings, expands local `$ref`/`$defs`, and preserves
required properties, types and array items. The listing property named `title`
is retained.

On installed `google-genai==3.7.0`, intercepted `client._api_client.request` before
any transport call, with an offline placeholder key. All three SDK options were
compared: the original Pydantic `response_schema`, cleaned dict `response_schema`,
and cleaned dict `response_json_schema`. The original sends
`"responseSchema": {"additional_properties": false, ...}` and the same nested
field under `visual_evidence`. Both cleaned alternatives omit it. The chosen
option produces this exact generation configuration excerpt:

```json
{
  "responseJsonSchema": {
    "properties": {
      "title": {"type": "string"},
      "description": {"type": "string"},
      "tags": {"items": {"type": "string"}, "type": "array"},
      "visual_evidence": {
        "properties": {
          "product_type": {"type": "string"},
          "visible_text": {"type": "string"},
          "design_summary": {"type": "string"}
        },
        "required": ["product_type", "visible_text", "design_summary"],
        "type": "object"
      },
      "needs_review": {"type": "boolean"},
      "warnings": {"items": {"type": "string"}, "type": "array"}
    },
    "required": ["title", "description", "tags", "visual_evidence", "needs_review", "warnings"],
    "type": "object"
  },
  "thinkingConfig": {"thinking_level": "MINIMAL"}
}
```

`thinking_config` remains MINIMAL as requested. The pinned SDK defines
`ThinkingLevel.MINIMAL = 'MINIMAL'` in `google/genai/types.py:455-461`, accepts it
in `ThinkingConfig.thinking_level` (`types.py:6165`), and forwards thinking_config
into `thinkingConfig` (`models.py:1396-1397`). The intercepted payload above
confirms the SDK's exact snake-case nested spelling; there was no SDK evidence
that MINIMAL is invalid. Offline serialization establishes SDK support only;
Google acceptance and actual model behavior remain for the coordinator's live
request.

## Diagnostics and startup

`GeminiError.detail` contains HTTP code, a recognized Google RPC status and up to
300 characters of the redacted, whitespace-collapsed APIError.message. It never
copies exception strings, request/response bodies, provider details, prompts or
image bytes. AIza-style keys, key= query values, API-key assignments and Bearer
tokens are redacted before truncation. Local exceptions expose their class only.
The queue stores a Vietnamese explanation plus detail, capped at 400 characters;
logs include only failure class and kind. The review panel and job-chip tooltip
show both code and message using safe DOM text; admin recent errors also include
the saved message.

The shared launcher now continues after first .env creation, asks for the missing
real key via getpass on interactive stdin (M selects mock), and reuses the existing
restricted temporary-file + fsync + os.replace writer for all startup settings.
Getpass's echoed fallback is disabled by treating GetPassWarning as an error.
Noninteractive missing-key startup still returns configuration exit code 2.
Both startup scripts use a requirements SHA-256 stamp inside .venv; failed installs
do not update the stamp. Windows failures converge on :fail with Vietnamese text
and pause, and normal server exit also pauses. POSIX startup reports failures and
waits for Enter only on interactive stdin. README and contracts describe this flow.

## Verification

Targeted tests: `100 passed in 14.32s` before the additional admin integration test.
Full suite (exit 0), with `RUN_LIVE_GEMINI=0`:

```text
.venv\Scripts\python.exe -m pytest -q
........................................................................ [ 86%]
............................................                             [100%]
331 passed, 1 skipped in 71.52s (0:01:11)
```

`git diff --check` also passed. POSIX startup was updated but not executed on
this Windows host.
Windows startup verification: `scripts/verify_windows_startup.py` exited 0 in an
isolated install with spaces, from a different working directory, using offline
pip mode. It verified missing .env creation, privately generated secret, visible
configuration failure, dependency-install skip on the next run, mock migration,
interactive admin prompt and dotenv bind address. It intentionally supplies EOF
before admin creation, so no server or provider is started.

An additional offline Windows check ran the real `start.bat` in a temporary
installation with stub launcher/CLI/Uvicorn modules. All eight cases passed:

- Preparation, migration, admin, address and server failures each exited 1 and
  displayed the pause prompt.
- Normal server exit returned 0 and displayed the pause prompt.
- A changed requirements hash invoked pip with `PIP_NO_INDEX=1` and updated the
  stamp after successful installation of already-installed dependencies.
- An intentionally unavailable package failed offline, displayed the pause
  prompt and preserved the previous stamp.

Temporary logs and machine-readable results are under
`.pytest_cache/t6-startup-exits-cb5624ca/`; the real requirements stamp was restored
after the check. No application server or provider was started. This follow-up
changed only this report; the full-suite result above remains applicable.

No live Gemini request was made. `tests/live/test_smoke.py` is unchanged and remains
opt-in; the full-suite run explicitly disables RUN_LIVE_GEMINI. The coordinator
still needs to review this commit and run its one authorized live request.

## Files changed

- Runtime: `app/services/gemini.py`, `app/services/queue.py`, `app/routes/admin.py`,
  `app/launcher.py`, `app/static/app.js`, `app/static/admin.js`.
- Startup/docs: `start.bat`, `start.sh`, `README.md`, `docs/CONTRACTS.md`,
  `scripts/verify_windows_startup.py`, `docs/T6_DELIVERY.md`.
- Tests: `tests/test_gemini_real.py`, `tests/test_queue.py`,
  `tests/test_admin_api.py`, `tests/test_launcher.py`.
