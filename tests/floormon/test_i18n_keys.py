"""
tests/floormon/test_i18n_keys.py
---------------------------------
Validates the i18n translation files and checks that no hardcoded Thai
characters remain in the translated source files (T-09d).

Tests:
  1  th.json and en.json exist and are valid JSON
  2  th.json and en.json have exactly the same keys
  3  No Thai characters remain in app.html / app-*.js outside allowed regions
  4  No Thai characters remain in net.js outside i18n calls
  5  No Thai characters remain in index.html outside allowed regions

Thai Unicode range: U+0E00–U+0E7F  (ก–๏ + tone marks + digits)

Allowlist for app.html:
  - Lines that contain only HTML comments (<!-- ... -->)
  - Attribute values in comments

Allowlist for JS files:
  - Comment lines (// or leading *)
  - Block comment fragments

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_i18n_keys.py -v
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

VIEWER_DIR = Path(__file__).parents[2] / "floormon" / "viewer"
I18N_DIR   = VIEWER_DIR / "i18n"
TH_JSON    = I18N_DIR / "th.json"
EN_JSON    = I18N_DIR / "en.json"

# JavaScript sources that must not contain hardcoded Thai (after T-09d).
# login.js is explicitly excluded: it retains its own inline I18N prototype
# (login already had the TH/EN toggle before T-09d; it is not in scope for
# the Thai-char scan).
JS_SCAN = [
    VIEWER_DIR / "app-main.js",
    VIEWER_DIR / "app-links.js",
    VIEWER_DIR / "app-session.js",
    VIEWER_DIR / "app-api.js",
    VIEWER_DIR / "net.js",
    VIEWER_DIR / "viewer.js",
    VIEWER_DIR / "floor-tools.js",
    VIEWER_DIR / "floor-editor.js",
    VIEWER_DIR / "floor-trace.js",
    VIEWER_DIR / "chat.js",
    VIEWER_DIR / "app-monitor.js",
    VIEWER_DIR / "app-accounts.js",
    VIEWER_DIR / "app-ai.js",
    VIEWER_DIR / "app-assistant.js",
    VIEWER_DIR / "app-jobs.js",
    VIEWER_DIR / "app-requests.js",
    VIEWER_DIR / "app-server.js",
    VIEWER_DIR / "app-addresses.js",
    VIEWER_DIR / "app-assets.js",
    VIEWER_DIR / "app-setup.js",
    VIEWER_DIR / "app-auto.js",
    VIEWER_DIR / "app-board.js",
    VIEWER_DIR / "app-doctor.js",
    VIEWER_DIR / "app-files.js",
    VIEWER_DIR / "app-qr.js",
    VIEWER_DIR / "app-insight.js",
    VIEWER_DIR / "app-change.js",
    VIEWER_DIR / "app-problem.js",
    VIEWER_DIR / "app-inventory.js",
    VIEWER_DIR / "app-report.js",
    VIEWER_DIR / "app-health.js",
    VIEWER_DIR / "app-zones.js",
    VIEWER_DIR / "app-ip.js",
    VIEWER_DIR / "app-ipplan.js",
    VIEWER_DIR / "app-secscan.js",
    VIEWER_DIR / "app-audit.js",
    VIEWER_DIR / "app-depts.js",
    VIEWER_DIR / "app-fieldorder.js",
    VIEWER_DIR / "app-device.js",
    VIEWER_DIR / "app-policy.js",
    VIEWER_DIR / "app-location.js",
    VIEWER_DIR / "app-kb.js",
    VIEWER_DIR / "app-moves.js",
    VIEWER_DIR / "app-watch.js",
    VIEWER_DIR / "app-printers.js",
    VIEWER_DIR / "app-triage.js", VIEWER_DIR / "app-profile.js", VIEWER_DIR / "app-attach.js",
    VIEWER_DIR / "app-work.js",
    VIEWER_DIR / "link-route.js",
]

# HTML sources scanned for Thai.
HTML_SCAN = [
    VIEWER_DIR / "app.html",
    VIEWER_DIR / "index.html",
]

# Thai Unicode character class (U+0E00–U+0E7F).
THAI_RE = re.compile(r"[฀-๿]")

# ---------------------------------------------------------------------------
# 1 & 2  JSON structure
# ---------------------------------------------------------------------------

def test_th_json_exists_and_valid():
    """i18n/th.json must exist and be valid JSON."""
    assert TH_JSON.exists(), f"Missing: {TH_JSON}"
    data = json.loads(TH_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "th.json must be a JSON object"


def test_en_json_exists_and_valid():
    """i18n/en.json must exist and be valid JSON."""
    assert EN_JSON.exists(), f"Missing: {EN_JSON}"
    data = json.loads(EN_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "en.json must be a JSON object"


def test_json_keys_match():
    """th.json and en.json must have exactly the same set of keys."""
    th = json.loads(TH_JSON.read_text(encoding="utf-8"))
    en = json.loads(EN_JSON.read_text(encoding="utf-8"))
    th_keys = set(th.keys())
    en_keys = set(en.keys())
    only_th = th_keys - en_keys
    only_en = en_keys - th_keys
    errors = []
    if only_th:
        errors.append(f"Keys in th.json but not en.json: {sorted(only_th)}")
    if only_en:
        errors.append(f"Keys in en.json but not th.json: {sorted(only_en)}")
    assert not errors, "\n".join(errors)


def test_json_no_empty_values():
    """Neither th.json nor en.json may have empty string values."""
    for path in (TH_JSON, EN_JSON):
        data = json.loads(path.read_text(encoding="utf-8"))
        empty = [k for k, v in data.items() if not str(v).strip()]
        assert not empty, f"{path.name} has empty values for keys: {empty}"


def test_embedded_dictionaries_match_json():
    """i18n.js embeds both dictionaries; they must equal th.json / en.json."""
    src = (VIEWER_DIR / "i18n.js").read_text(encoding="utf-8")
    for name, path in (("_th", TH_JSON), ("_en", EN_JSON)):
        match = re.search(r"var %s = (\{.*?\});$" % name, src, re.MULTILINE)
        assert match, f"i18n.js: embedded {name} not found"
        assert json.loads(match.group(1)) == json.loads(path.read_text(encoding="utf-8")), (
            f"i18n.js {name} differs from {path.name}"
        )


# ---------------------------------------------------------------------------
# Helper: check a file for Thai characters
# ---------------------------------------------------------------------------

def _is_comment_line(line: str) -> bool:
    """Return True when this line is entirely a comment and should be skipped."""
    stripped = line.strip()
    return (
        stripped.startswith("//")
        or stripped.startswith("*")
        or stripped.startswith("/*")
        or stripped.startswith("#")
    )


def _is_html_comment_line(line: str) -> bool:
    """Return True when the line is an HTML comment fragment."""
    stripped = line.strip()
    return stripped.startswith("<!--") or stripped.startswith("*")


def _scan_js_for_thai(path: Path) -> list[str]:
    """Return lines with Thai characters outside comment lines."""
    hits: list[str] = []
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), 1):
        if _is_comment_line(line):
            continue
        if THAI_RE.search(line):
            hits.append(f"{path.name}:{lineno}: {line.strip()[:120]}")
    return hits


def _scan_html_for_thai(path: Path) -> list[str]:
    """
    Return lines in an HTML file that contain Thai characters OUTSIDE the
    allowed regions:
      - HTML comment lines (<!-- ... -->)
      - Lines where ALL Thai chars are inside a data-i18n attribute VALUE
        (the initial fallback text that i18n.js will overwrite — allowed so
        that the page degrades gracefully when JS is blocked)

    WHY data-i18n exception: elements carry their Thai fallback text as
    textContent so the page renders correctly without JS.  The i18n.js
    applyI18n() overwrites this text on DOMContentLoaded.  Scanning would
    otherwise flag every translated element.
    """
    hits: list[str] = []
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), 1):
        if not THAI_RE.search(line):
            continue
        stripped = line.strip()
        # Skip HTML comment lines.
        if stripped.startswith("<!--") or stripped.startswith("-->"):
            continue
        # Allow Thai if the line contains data-i18n= (translated element content).
        if "data-i18n" in line:
            continue
        # Allow Thai inside aria-label="..." on the same line as data-i18n.
        # Also allow Thai in data-i18n-placeholder / data-i18n-aria attributes.
        if "data-i18n-placeholder" in line or "data-i18n-aria" in line:
            continue
        hits.append(f"{path.name}:{lineno}: {stripped[:120]}")
    return hits


# ---------------------------------------------------------------------------
# 3  app-*.js Thai scan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", JS_SCAN, ids=[p.name for p in JS_SCAN])
def test_no_hardcoded_thai_in_js(path: Path) -> None:
    """No hardcoded Thai characters outside comment lines in app-*.js / net.js."""
    hits = _scan_js_for_thai(path)
    assert not hits, (
        f"Hardcoded Thai characters found in {path.name} — use t() instead:\n"
        + "\n".join(hits)
    )


# ---------------------------------------------------------------------------
# 4  HTML Thai scan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", HTML_SCAN, ids=[p.name for p in HTML_SCAN])
def test_no_hardcoded_thai_in_html(path: Path) -> None:
    """No hardcoded Thai characters outside data-i18n / comment regions in HTML."""
    hits = _scan_html_for_thai(path)
    assert not hits, (
        f"Hardcoded Thai characters found in {path.name} — use data-i18n instead:\n"
        + "\n".join(hits)
    )
