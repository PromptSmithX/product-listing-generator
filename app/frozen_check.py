"""Offline verification executed by the actual frozen exe, without loading .env."""
import ssl
import sys
from pathlib import Path


def self_check() -> dict:
    import certifi
    import httpx
    from google import genai
    from google.genai import types
    import openpyxl
    from PIL import Image
    from zoneinfo import ZoneInfo
    from app.paths import resource_path

    ca = Path(certifi.where())
    assert ca.is_file()
    if getattr(sys, "frozen", False):
        assert ca.is_relative_to(Path(sys._MEIPASS))
    context = ssl.create_default_context(cafile=str(ca))
    assert context.cert_store_stats()["x509_ca"] > 0
    with httpx.Client(verify=context, trust_env=False):
        pass
    # Construct both SDK transports with the bundled CA, without making a request.
    client = genai.Client(api_key="offline-self-check-placeholder", http_options=types.HttpOptions(
        client_args={"verify": context}, async_client_args={"verify": context}))
    client.close()
    assert ZoneInfo("America/Los_Angeles")
    assert resource_path("app/migrations/004_local_user.py").is_file()
    assert resource_path("app/templates/workspace.html").is_file()
    assert Image.new("RGB", (1, 1)).size == (1, 1)
    assert openpyxl.Workbook().active is not None
    renderer = False
    if sys.platform == "win32":
        import clr
        import webview.platforms.winforms
        import webview.platforms.edgechromium
        renderer = True
    return {"passed": True, "frozen": bool(getattr(sys, "frozen", False)),
            "python": sys.version.split()[0], "ca_file": str(ca),
            "ca_certificates": context.cert_store_stats()["x509_ca"],
            "google_genai_httpx_ssl": True, "native_renderer_imported": renderer}
