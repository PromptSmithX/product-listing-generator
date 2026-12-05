from app.frozen_check import self_check


def test_offline_sdk_ssl_context_and_packaged_resources():
    result = self_check()
    assert result['passed'] and result['google_genai_httpx_ssl']
    assert result['ca_certificates'] > 0


def test_real_frozen_gemini_transport_uses_bundled_ca(settings, monkeypatch):
    import ssl
    import sys
    from app.services.gemini import RealGeminiClient
    from google import genai
    captured = {}
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(genai, 'Client', lambda **options: captured.update(options))
    RealGeminiClient(settings, api_key='offline-test-placeholder')
    options = captured['http_options']
    context = options.client_args['verify']
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.cert_store_stats()['x509_ca'] > 0
    assert options.async_client_args['verify'] is context
