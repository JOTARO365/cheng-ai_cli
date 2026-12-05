"""The rules that turn what was seen into findings.  Levels come from this table, never from a model."""
from __future__ import annotations

from typing import Any

LEVELS = ("info", "low", "medium", "high")
RULE_LEVEL = {
    "unknown_device": "medium", "missing_device": "low", "moved_device": "low",
    "telnet_open": "high", "camera_stream_open": "high", "camera_login_unknown": "medium",
    "firmware_bad": "medium", "firmware_not_checked": "info", "new_on_network": "info", "ports_changed": "low",
    "randomised_mac": "info",
}


def finding(code: str, subject: str, device_id: str = "", **evidence: Any) -> dict:
    return {"code": code, "level": RULE_LEVEL[code], "subject": subject, "device_id": device_id, "evidence": evidence}


def worst(rows: list[dict]) -> str:
    return max((r["level"] for r in rows), key=LEVELS.index, default="info")


def version_key(text: str) -> tuple:
    parts = []
    for piece in str(text).replace("-", ".").replace("_", ".").split("."):
        parts.append((0, int(piece)) if piece.isdigit() else (1, piece))
    return tuple(parts)


def firmware_check(vendor: str, model: str, version: str, policy: dict) -> dict | None:
    """policy: {"vendor model": {"minimum": "5.4.0", "bad": ["5.3.1"]}} typed in by the administrator.  Nothing is
    ever said to be safe: a version that is not on the list is "not checked", not "fine"."""
    rule = policy.get(f"{vendor} {model}".strip()) or policy.get(vendor)
    if not version:
        return None
    if not isinstance(rule, dict):
        return finding("firmware_not_checked", f"{vendor} {model}".strip(), version=version, why="no entry in the administrator's list")
    bad = [str(b) for b in rule.get("bad", [])]
    minimum = rule.get("minimum")
    if version in bad:
        return finding("firmware_bad", f"{vendor} {model}".strip(), version=version, why="listed as bad")
    if minimum and version_key(version) < version_key(str(minimum)):
        return finding("firmware_bad", f"{vendor} {model}".strip(), version=version, why=f"below the minimum {minimum}")
    return None
