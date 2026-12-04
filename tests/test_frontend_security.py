import re

from app.config import ROOT_DIR


def test_scripts_only_use_safe_dom_and_no_code_execution():
    scripts = list((ROOT_DIR / "app/static").glob("*.js"))
    assert scripts
    banned = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|eval)\b|document\s*\.\s*write\b|new\s+Function\s*\(")
    for path in scripts:
        content = path.read_text(encoding="utf-8")
        assert not banned.search(content), path
        assert "localStorage" not in content
        assert not re.search(r"https?://", content), path


def test_templates_have_no_inline_code_or_cdn():
    for path in (ROOT_DIR / "app/templates").glob("*.html"):
        content = path.read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*\bsrc=)", content, re.I), path
        assert not re.search(r"\bon\w+\s*=|\bstyle\s*=|<style\b|\|\s*safe\b", content, re.I), path
        assert not re.search(r"(?:src|href)=[\"'](?:https?:)?//", content, re.I) or "aistudio.google.com/rate-limit" in content


def test_generation_only_explicit_no_timer_dispatch():
    common = (ROOT_DIR / "app/static/common.js").read_text(encoding="utf-8")
    assert "2500" in common
    assert "document.hidden" in common
    assert "visibilitychange" in common
    assert "X-CSRF-Token" in common
    assert "America/Los_Angeles" in common
    assert "Intl.DateTimeFormat" in common
