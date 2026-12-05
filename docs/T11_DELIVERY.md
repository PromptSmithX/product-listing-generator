# T11 delivery: Windows staff installer

## Installer and build

`build.bat` creates an isolated `.venv-build`, upgrades pip/PyInstaller, installs
the pinned application requirements, runs the complete offline pytest suite,
downloads and checks the Microsoft signature on the official WebView2
bootstrapper, generates the icon and Windows version resource, builds the
windowed onedir app, runs its offline frozen self-check and compiles Inno Setup 6.
Version comes only from `app/__init__.py` (`1.0.0`). Missing ISCC prints
`winget install JRSoftware.InnoSetup`; discovery supports both Program Files
(x86) and the per-user Inno Setup directory.

The real build uses Python **3.14.2 x64**, **PyInstaller 6.22.3**, hooks **2026.10**,
**pythonnet 3.2.1**, **clr_loader 0.3.1** and **Inno Setup 6.7.3**. Inno was installed
with `winget install --id JRSoftware.InnoSetup --exact --scope user --silent`.
Both Python.NET initialization and the frozen WinForms/EdgeChromium imports work
on 3.14, so no older Python was needed. A developer can create `.venv-build` with
`py -3.13 -m venv .venv-build` (or 3.12) if their interpreter/dependency combination
requires it; this does not change the source-development environment.

Output:

```text
dist/ProductListingGenerator-Setup-1.0.0.exe
dist/ProductListingGenerator/ProductListingGenerator.exe
dist/ProductListingGenerator/_internal/...
```

The built Setup.exe is **36,785,939 bytes (35.08 MiB)**, SHA256
`AC350E11237D74862E5BE242E9F558ACC7C5EF305C74BCDCAB7BD5714791FDCE`.
The app exe has FileVersion/ProductVersion `1.0.0` and the generated icon.

The spec collects templates/static, SQL and Python migrations, prompts,
`.env.example`, tzdata, openpyxl, Pillow, google.genai, certifi, pydantic and
Uvicorn, plus webview, its EdgeChromium/WinForms assemblies, Python.NET and
clr_loader native/.NET DLLs. The icon is generated with Pillow; the small `.ico`
is also included in source. Real `.env`, data, exports, build environments,
distributables and the downloaded bootstrapper are excluded from Git and from
the installed program-file payload.

## Staff installation and lifecycle

The lowest-privilege installer supports Windows 10/11 x64 and installs by default
to `%LOCALAPPDATA%\Programs\ProductListingGenerator`. It supplies Vietnamese and
English setup languages, Desktop/Start Menu shortcuts, Windows Apps uninstall
registration and the finish-page **Mở ứng dụng** checkbox. The fixed AppId is
`{5BB51AC5-ED21-4AE8-9E6A-BDEDE6751D40}`.

WebView2 detection reads nonempty/non-`0.0.0.0` `pv` values under the requested
HKLM `SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`
and HKCU `Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`.
If absent, setup extracts and waits for the bundled official bootstrapper with
`/silent /install`. If installation fails, setup explains the browser fallback.
The bootstrapper is downloaded at build time from
[Microsoft](https://go.microsoft.com/fwlink/p/?LinkId=2124703); the staff PC needs
Internet to install the evergreen runtime.

The desktop holds `ProductListingGenerator.Desktop.1` as a named Windows mutex.
Inno's AppMutex blocks upgrade/uninstall until the app is closed; CloseApplications
is also enabled. Program files are overwritten during upgrade, while `.env`,
`data` and `exports` are never installed over or deleted. Uninstall retains them
unless the interactive user explicitly answers Yes to **Xoá cả dữ liệu và API key?**.
Silent uninstall always preserves them. Reinstallation into the same directory
reuses the private configuration and data.

## First launch, fallback and HTTPS

The frozen app creates `.env` beside the exe from its bundled public example,
persists a random APP_SECRET_KEY when missing/blank and creates data, logs and
exports directories. The existing migration loader reads the bundled SQL and
`.py` resources and initializes the local user/database. Zero API keys still
opens the UI and does not call Gemini. Duplicate launches retain the Vietnamese
already-running message and do not disturb the first process.

WebView import, Python.NET and window-start errors are logged with the real
exception type, message and source locations, with credentials/token redacted.
The app opens the local URL in the default browser and keeps the server/worker
alive behind the Vietnamese **Đang chạy – bấm OK để thoát** dialog. Closing that
dialog stops the server and releases the worker lock. Normal native close also
shuts down the server in the outer finally block, so a failed GUI cannot stop
the fallback prematurely. Error dialogs include **Gửi file data\logs\desktop.log cho IT**.

Frozen RealGeminiClient explicitly builds a validating SSL context from
`certifi.where()` for both SDK transports. `--self-check --self-check-output <file>`
constructs SSL contexts, an httpx client and a google.genai client without making
any request or loading `.env`; it also checks timezone, workbook, image,
template/migration resources and native renderer imports. The real frozen check
finds **113 CA certificates** in `_internal/certifi/cacert.pem`.

## Verification

All Gemini operations are offline mocks; the real repository `.env` was never
read or printed. The install verifier edits only its new installed `.env`.
The opt-in live test remains disabled with `RUN_LIVE_GEMINI=0`.

Build and installed verification commands:

```bat
build.bat
.venv-build\Scripts\python.exe scripts\verify_installer.py
```

Final results (both commands completed successfully):

```text
pytest: 356 passed, 1 skipped, 1 warning in 47.60s
frozen self-check: passed=true, Python=3.14.2, CA certificates=113
installed smoke: passed=true, native_window=true, no_python_on_path=true
products=2, jobs=2, xlsx_rows=2, second_launch_friendly=true
upgrade_preserved_keys=true, silent_uninstall_kept_data=true
reinstall_kept_keys_and_products=true, frozen_pythonnet_browser_fallback=true
pip check: No broken requirements found
git diff --check: passed
```

The skip is the explicitly opt-in live Gemini test; the warning is the upstream
FastAPI/OpenTelemetry deprecation. The accepted installation is at
`C:\Users\TPV\AppData\Local\Temp\PLG-T11-y1joe1p_\Staff App`; the verified export is
`exports/noi-dung-san-pham-20261205-202344.xlsx` within it. All app processes were
closed and the deliberately removed Python.Runtime.dll was restored after the
fallback check.

The acceptance script runs the real Setup.exe with
`/VERYSILENT /CURRENTUSER /SUPPRESSMSGBOXES /NORESTART /DIR=<temp>` and launches
the installed exe from a different cwd with PATH exactly
`C:\Windows\System32;C:\Windows`, removing Python/venv and application settings
overrides. It verifies zero-key first startup, persisted secret and directories,
the actual WinForms native window, health/worker readiness, CSRF rejection
without the launch token, token-authenticated key ingestion, upload of two
images, mock generation and a two-row Excel file in the installed exports folder.
It observes the friendly second-process dialog, verifies upgrade preservation,
silent uninstall preservation and reinstallation keeping keys/products. It also
temporarily removes only the installed Python.Runtime.dll to exercise a real
frozen browser fallback and its dialog lifetime, restores the DLL and checks
that logs contain the actual failure without the fake key or secret.

Evidence is ignored under `.pytest_cache/t11-artifacts/` (installed-smoke.json,
install/upgrade/uninstall/reinstall logs), `build/frozen-self-check.json` and
`build-t11.log`. The isolated installed directory stays under `%TEMP%\PLG-T11-*`
for inspection. The host already has WebView2; a completely fresh VM and the
missing-runtime bootstrapper branch were not exercised by this host test.
Native Windows installation, Python isolation and a real missing-Python.NET-DLL
fallback are exercised; no claim is made that PATH isolation is a fresh Windows VM.

The installer is unsigned, so README documents SmartScreen **More info → Run
anyway**, data location, updates/uninstall and the developer build command.
Upstream references: [PyInstaller](https://pyinstaller.org/),
[Python.NET compatibility](https://pythonnet.github.io/),
[Inno AppMutex](https://jrsoftware.org/inno-setup/documentation/topic_setup_appmutex.htm)
and [Inno translations](https://jrsoftware.org/inno-setup/translations).

## Files changed

- Runtime: app version, launcher bootstrap, desktop fallback/mutex/self-check,
  frozen TLS options and offline dependency checker.
- Packaging: completed spec, generated icon/version resource builder, Inno script,
  attributed Vietnamese translation and one-command build scripts.
- Verification: first-run/desktop/SSL tests and real installed-app acceptance script.
- Docs: README staff installation/developer build sections and this delivery report;
  ignore rules for build output, build venv and downloaded vendor files.
