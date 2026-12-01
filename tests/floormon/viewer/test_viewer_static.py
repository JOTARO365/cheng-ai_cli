"""
tests/floormon/viewer/test_viewer_static.py
-------------------------------------------
Static / security tests for floormon/viewer/** (no browser required).

Tests:
  1-4  Security grep: no innerHTML, eval, insertAdjacentHTML, document.write
  5    CSP meta present and blocks inline scripts
  6    No inline <script>...</script> blocks in index.html
  7    Fixture validation: office1.cub + office1.floor.json pass Python validator
  8    Fixture .cub has exactly one player start
  9    Fixture floor.json has 6 rooms and 14 devices
 10    Viewer source files load only from 'self' (no external CDN links)
 11    No secrets (API keys / tokens) in viewer sources

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/viewer/test_viewer_static.py -v
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

VIEWER_DIR = Path(__file__).parents[3] / "floormon" / "viewer"
FIXTURES   = VIEWER_DIR / "fixtures"

JS_FILES   = list(VIEWER_DIR.glob("*.js"))
HTML_FILES = list(VIEWER_DIR.glob("*.html"))
CSS_FILES  = list(VIEWER_DIR.glob("*.css"))
ALL_SRC    = JS_FILES + HTML_FILES + CSS_FILES


# ---------------------------------------------------------------------------
# Security grep tests (D19 / SECURITY §3)
# ---------------------------------------------------------------------------

FORBIDDEN_PATTERNS: list[tuple[str, str]] = [
    # (description, regex)
    ("innerHTML",           r"\.innerHTML\s*[=+]"),
    ("eval",                r"\beval\s*\("),
    ("insertAdjacentHTML",  r"insertAdjacentHTML\s*\("),
    ("document.write",      r"document\.write\s*\("),
    ("outerHTML assign",    r"\.outerHTML\s*="),
]


@pytest.mark.parametrize("description,pattern", FORBIDDEN_PATTERNS, ids=[d for d, _ in FORBIDDEN_PATTERNS])
def test_no_forbidden_pattern(description: str, pattern: str) -> None:
    """No JS source under floormon/viewer/ uses forbidden DOM-write patterns."""
    hits: list[str] = []
    rx = re.compile(pattern)
    for path in JS_FILES:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if rx.search(line):
                hits.append(f"{path.relative_to(VIEWER_DIR)}:{lineno}: {line.strip()}")
    assert not hits, (
        f"Forbidden pattern '{description}' found in viewer sources:\n"
        + "\n".join(hits)
    )


# ---------------------------------------------------------------------------
# CSP and inline-script tests
# ---------------------------------------------------------------------------

def test_csp_meta_present() -> None:
    """index.html must contain a Content-Security-Policy meta tag."""
    html = (VIEWER_DIR / "index.html").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in html, "CSP meta tag missing from index.html"


def test_csp_blocks_inline_script() -> None:
    """CSP must NOT include 'unsafe-inline' in script-src."""
    html = (VIEWER_DIR / "index.html").read_text(encoding="utf-8")
    # Find the CSP content attribute value.
    m = re.search(r'Content-Security-Policy["\s]+content="([^"]+)"', html, re.IGNORECASE)
    assert m, "CSP meta content attribute not found"
    policy = m.group(1)
    # Extract script-src directive.
    script_src = ""
    for directive in policy.split(";"):
        d = directive.strip()
        if d.startswith("script-src"):
            script_src = d
            break
    if not script_src:
        # If no explicit script-src, default-src applies.
        for directive in policy.split(";"):
            d = directive.strip()
            if d.startswith("default-src"):
                script_src = d
                break
    assert script_src, "Neither script-src nor default-src found in CSP"
    assert "'unsafe-inline'" not in script_src, (
        f"CSP script-src must not allow 'unsafe-inline':\n  {script_src}"
    )


def test_no_inline_script_blocks() -> None:
    """index.html must not contain inline <script>…</script> blocks with JS content."""
    html = (VIEWER_DIR / "index.html").read_text(encoding="utf-8")
    # Allow empty script tags and type="module" src= tags but not inline code.
    for m in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.DOTALL | re.IGNORECASE):
        attrs   = m.group(1)
        content = m.group(2).strip()
        if content:
            pytest.fail(
                f"Inline script content found in index.html (attrs={attrs!r}):\n{content[:120]}"
            )


# ---------------------------------------------------------------------------
# Fixture validation (Python validator mirrors JS validator)
# ---------------------------------------------------------------------------

def test_fixture_cub_validates() -> None:
    """office1.cub in viewer/fixtures/ must pass the Python .cub validator."""
    from floormon.floors.validator import validate_floor
    cub  = FIXTURES / "office1.cub"
    jsn  = FIXTURES / "office1.floor.json"
    result = validate_floor(cub, jsn)
    assert result.ok, "Fixture validation failed:\n" + "\n".join(result.errors)


def test_fixture_cub_one_player() -> None:
    """The fixture .cub must have exactly one player start character in the map section."""
    text = (FIXTURES / "office1.cub").read_text(encoding="utf-8")
    # Find start of map block (first blank line after headers).
    lines = text.splitlines()
    map_start = 0
    for i, line in enumerate(lines):
        if line.strip() == "" and any(lines[j].strip() for j in range(i)):
            map_start = i + 1
            break
    map_text = "\n".join(lines[map_start:])
    # In the map section, N/S/E/W are player-start chars (not header keys).
    player_chars = sum(map_text.count(ch) for ch in "NSEW")
    assert player_chars == 1, f"Expected 1 player start in map section, found {player_chars}"


def test_fixture_floor_json_rooms() -> None:
    """The fixture floor.json must have 14 rooms (prototype layout, task B 2026-11-27)."""
    data = json.loads((FIXTURES / "office1.floor.json").read_text(encoding="utf-8"))
    assert len(data["rooms"]) == 14, f"Expected 14 rooms, got {len(data['rooms'])}"


def test_fixture_floor_json_devices() -> None:
    """The fixture floor.json must have 12 devices (prototype 9 + 3 extra, task B 2026-11-27)."""
    data = json.loads((FIXTURES / "office1.floor.json").read_text(encoding="utf-8"))
    assert len(data["devices"]) == 12, f"Expected 12 devices, got {len(data['devices'])}"


# ---------------------------------------------------------------------------
# No external CDN links
# ---------------------------------------------------------------------------

def test_no_external_cdn_links() -> None:
    """Viewer sources must not load scripts or styles from external CDNs."""
    CDN_PATTERN = re.compile(
        r'(https?://|//)(cdn\.|unpkg\.com|jsdelivr|cloudflare|google\.com)',
        re.IGNORECASE,
    )
    hits: list[str] = []
    for path in ALL_SRC:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if CDN_PATTERN.search(line):
                hits.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not hits, "External CDN links found in viewer sources:\n" + "\n".join(hits)


# ---------------------------------------------------------------------------
# No secrets
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# FX-49 — floor allowlist via ?floor= query parameter
# ---------------------------------------------------------------------------

def test_viewer_has_floor_allowlist() -> None:
    """viewer.js must define FLOOR_ALLOWLIST for safe floor selection."""
    text = (VIEWER_DIR / "viewer.js").read_text(encoding="utf-8")
    assert "FLOOR_ALLOWLIST" in text, (
        "viewer.js must define FLOOR_ALLOWLIST (FX-49: allowlisted floor selection)"
    )


def test_floor_allowlist_contains_office1() -> None:
    """FLOOR_ALLOWLIST must include an 'office1' entry pointing to floors/."""
    text = (VIEWER_DIR / "viewer.js").read_text(encoding="utf-8")
    assert '"office1"' in text, (
        "FLOOR_ALLOWLIST must include 'office1' (FX-49)"
    )
    assert "../floors/" in text, (
        "FLOOR_ALLOWLIST office1 paths must reference ../floors/ relative to viewer/"
    )


def test_viewer_reads_floor_query_param() -> None:
    """viewer.js must read the ?floor= query param via URLSearchParams."""
    text = (VIEWER_DIR / "viewer.js").read_text(encoding="utf-8")
    assert "URLSearchParams" in text, (
        "viewer.js must use URLSearchParams to read ?floor= (FX-49)"
    )


def test_viewer_rejects_unknown_floor() -> None:
    """viewer.js must show an error for floor names not in the allowlist."""
    text = (VIEWER_DIR / "viewer.js").read_text(encoding="utf-8")
    assert "Unknown floor" in text, (
        "viewer.js must show 'Unknown floor' error for invalid allowlist lookup (FX-49)"
    )


def test_viewer_loadfloor_has_try_catch() -> None:
    """loadFloor in viewer.js must wrap buildFloorModel in try/catch."""
    text = (VIEWER_DIR / "viewer.js").read_text(encoding="utf-8")
    # The try/catch block around buildFloorModel prevents TypeError from crashing the page.
    assert "try {" in text, (
        "viewer.js loadFloor must use try/catch around buildFloorModel (FX-47)"
    )


def test_error_banner_hidden_override() -> None:
    """viewer.css must override display on .error-banner[hidden] to prevent the
    .error-banner display:flex rule from showing the banner when the HTML
    [hidden] attribute is present (which would lay a dark overlay over the map).

    WHY: .error-banner sets display:flex; without an explicit [hidden] override
    the browser's attribute-based display:none is overridden by the class rule,
    permanently covering the map with a 70% dark layer even when no error exists.
    The fix requires EITHER a '.error-banner[hidden] { display:none }' rule OR
    a '.error-banner { display:none }' default with a separate ':not([hidden])'
    or similar activation rule that is NOT purely 'display:flex'.
    """
    css_text = (VIEWER_DIR / "viewer.css").read_text(encoding="utf-8")
    # Accept any pattern that proves .error-banner with [hidden] gets display:none.
    # Also accept the inverse pattern where display:flex is gated on :not([hidden]).
    has_hidden_override = bool(
        re.search(r'\.error-banner\s*\[hidden\]\s*\{[^}]*display\s*:\s*none', css_text)
        or re.search(r'\.error-banner:not\(\[hidden\]\)\s*\{[^}]*display\s*:\s*flex', css_text)
    )
    assert has_hidden_override, (
        "viewer.css must override .error-banner display for [hidden] attribute "
        "(e.g. '.error-banner[hidden] { display: none }') to prevent a permanent "
        "dark overlay covering the map when no error exists."
    )
    # Also verify .error-banner itself still has a display:flex rule (so the
    # banner actually shows when needed).
    has_flex = bool(re.search(r'\.error-banner\b[^}]*display\s*:\s*flex', css_text))
    assert has_flex, (
        "viewer.css must keep display:flex on .error-banner (so it shows when unhidden)."
    )


def test_no_secrets_in_viewer_sources() -> None:
    """Viewer sources must not contain assigned API keys, tokens, or passwords.

    Matches patterns that look like a secret VALUE assignment (key = "...",
    token = "...", Bearer <value>), not every occurrence of the word.
    False positives on words like "token set" or "colour tokens" in comments
    are avoided by requiring an assignment operator or a Bearer credential.
    """
    SECRET_PATTERN = re.compile(
        r'(api[_-]?key\s*=|apikey\s*=|password\s*=|secret\s*=|Bearer\s+[A-Za-z0-9_.\-]{8,})',
        re.IGNORECASE,
    )
    hits: list[str] = []
    for path in ALL_SRC:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            # Skip all comment lines (single-line and block comment fragments).
            if (stripped.startswith("//") or stripped.startswith("*")
                    or stripped.startswith("#") or stripped.startswith("/*")):
                continue
            if SECRET_PATTERN.search(line):
                hits.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not hits, "Potential secrets found in viewer sources:\n" + "\n".join(hits)
