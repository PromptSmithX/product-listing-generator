"""Windows release build using only official WebView2 download assets."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import __version__


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def download(url, destination):
    if destination.is_file():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.download')
    try:
        urllib.request.urlretrieve(url, temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    os.environ['RUN_LIVE_GEMINI'] = '0'
    run(sys.executable, '-m', 'pytest', '-q')
    # Confirm Python.NET initializes on the selected packaging interpreter.
    run(sys.executable, '-c', 'import clr; import webview.platforms.winforms')
    candidates = [Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Inno Setup 6/ISCC.exe',
                  Path(os.environ['LOCALAPPDATA']) / 'Programs/Inno Setup 6/ISCC.exe']
    if shutil.which('ISCC.exe'):
        candidates.insert(0, Path(shutil.which('ISCC.exe')))
    compiler = next((p for p in candidates if p.is_file()), None)
    if compiler is None:
        raise SystemExit('Inno Setup 6 missing. Run: winget install JRSoftware.InnoSetup')
    download('https://go.microsoft.com/fwlink/p/?LinkId=2124703',
             ROOT / 'packaging/vendor/MicrosoftEdgeWebview2Setup.exe')
    run('powershell.exe', '-NoProfile', '-Command',
        "$sig = Get-AuthenticodeSignature -LiteralPath 'packaging/vendor/MicrosoftEdgeWebview2Setup.exe'; "
        "if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') { throw 'Invalid Microsoft bootstrapper signature' }")
    runpy.run_path(str(ROOT / 'packaging/build_assets.py'), run_name='__main__')
    run(sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', 'packaging/app.spec')
    report = ROOT / 'build/frozen-self-check.json'
    report.unlink(missing_ok=True)
    subprocess.run([str(ROOT / 'dist/ProductListingGenerator/ProductListingGenerator.exe'),
                    '--self-check', '--self-check-output', str(report)], cwd=ROOT, check=True, timeout=120)
    if not report.is_file():
        raise RuntimeError('Frozen self-check produced no report; see dist/ProductListingGenerator/data/logs/desktop.log')
    import json
    assert json.loads(report.read_text())['passed']
    run(str(compiler), '/DAppVersion=' + __version__, str(ROOT / 'packaging/installer.iss'))
    target = ROOT / f'dist/ProductListingGenerator-Setup-{__version__}.exe'
    print(f'Installer: {target} ({target.stat().st_size:,} bytes)', flush=True)


if __name__ == '__main__':
    main()
