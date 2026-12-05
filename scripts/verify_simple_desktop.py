"""Offline verification in a real, hidden Windows WebView2 desktop window."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
from openpyxl import load_workbook
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings
from app import desktop
from app.services import export as export_service


def main():
    if os.name != "nt":
        print("Windows WebView2 verification only")
        return 0
    import webview
    artifacts = ROOT / ".pytest_cache/t10-artifacts" / ("native-" + uuid4().hex[:8])
    artifacts.mkdir(parents=True)
    # No prepare() or Settings() default: never load the repository environment.
    settings = Settings.for_tests(DATA_DIR=artifacts / "data", GEMINI_MOCK=True,
                                  GEMINI_API_KEYS="offline-native-key-1234567890", GEMINI_API_KEY="")
    export_service.user_dir = lambda: artifacts
    opened = []
    export_service.os = SimpleNamespace(name="nt", startfile=opened.append)
    image = BytesIO()
    Image.new("RGB", (32, 32), (40, 120, 200)).save(image, "PNG")
    encoded = base64.b64encode(image.getvalue()).decode("ascii")
    loaded = threading.Event()
    failures = []
    evidence = {}
    native = {}

    def until(check, message, timeout=40):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(.1)
        raise AssertionError(message)

    def verify():
        window = native["window"]
        try:
            assert loaded.wait(30), "WebView2 page did not load"
            with httpx.Client(base_url=native["url"], trust_env=False) as client:
                until(lambda: window.evaluate_js("document.getElementById('key-badge').textContent.includes('1')"), "UI did not initialize")
                window.evaluate_js("""(() => {
                    document.getElementById('product-type').value = 'Mug';
                    const raw = Uint8Array.from(atob('IMAGE_BASE64'), c => c.charCodeAt(0));
                    const transfer = new DataTransfer();
                    for (const name of ['native-one.png', 'native-two.png']) transfer.items.add(new File([raw], name, {type:'image/png'}));
                    const input = document.getElementById('image-input');
                    input.files = transfer.files; input.dispatchEvent(new Event('change', {bubbles:true}));
                })()""".replace('IMAGE_BASE64', encoded))
                until(lambda: client.get('/api/products').json()['total'] == 2, "UI upload failed")
                until(lambda: not window.evaluate_js("document.getElementById('generate-all').disabled"), "Upload did not settle")
                window.evaluate_js("document.getElementById('generate-all').click()")
                until(lambda: all(p['current_revision'] for p in client.get('/api/products').json()['items']), "UI generation failed")
                before = client.get('/api/jobs').json()['total']
                window.evaluate_js("document.getElementById('generate-all').click()")
                until(lambda: not window.evaluate_js("document.getElementById('generate-all').disabled"), "Second generation did not settle")
                assert client.get('/api/jobs').json()['total'] == before == 2, "Completed products were regenerated"
                window.evaluate_js("document.getElementById('export-excel').click()")
                until(lambda: not window.evaluate_js("document.getElementById('export-result').hidden"), "Desktop save confirmation missing")
                message = window.evaluate_js("document.getElementById('export-result').textContent")
                paths = list((artifacts / 'exports').glob('*.xlsx'))
                assert len(paths) == 1 and str(paths[0].resolve()) in message
                assert paths[0].name.startswith('noi-dung-san-pham-')
                window.evaluate_js("document.getElementById('open-export-folder').click()")
                until(lambda: bool(opened), "Open folder button did not invoke the OS handler")
                assert opened == [str((artifacts / 'exports').resolve())]
                book = load_workbook(paths[0])
                rows = list(book.active.values)
                assert len(rows) == 3
                for row in rows[1:]:
                    record = dict(zip(rows[0], row))
                    assert record['title'] and record['description'] and record['tags']
                book.close()
                evidence.update(passed=True, renderer='edgechromium', hidden_native_window=True, products=2, jobs=2, xlsx_rows=2,
                                saved_path=str(paths[0].resolve()), visible_path_confirmed=True, open_folder_button=True)
        except BaseException as exc:
            failures.append(f"{type(exc).__name__}: {exc}")
        finally:
            window.destroy()

    class NativeView:
        def create_window(self, title, url, **options):
            native['url'] = url
            window = webview.create_window(title, url, hidden=True, **options)
            native['window'] = window
            window.events.loaded += lambda: loaded.set()
            return window

        def start(self, **options):
            webview.start(verify, **options)

    assert desktop.run_desktop(settings, webview_module=NativeView()) == 0
    if failures:
        raise AssertionError('; '.join(failures))
    (artifacts / 'native-smoke.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
    print(json.dumps(evidence), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
