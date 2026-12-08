"""Secrets and personal details that must not leave the machine inside text sent to a language model.

``scrub`` is applied to every piece of free text that goes out (floormon.work.triage.redact calls it).
It is a net with known holes, not a guarantee: ``canary.report`` plants fake secrets and says which
ones got through, and that report, not this docstring, is what to believe.
"""
from __future__ import annotations

import re

_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
# "password: x", "pwd=x", "token is x", "รหัสผ่านคือ x": a label, an explicit separator, then a value that
# looks like one (a digit, a symbol, or mixed case).  Without the separator a sentence that only mentions
# the word ("the token expired", "ลืมรหัสผ่าน ขอรีเซ็ต") is left alone.  A plain lowercase word as a
# password is a known hole.
_LABELLED = re.compile(
    r"(?i)\b(pass(?:word|wd)?|pwd|passcode|secret|token|api[ _-]?key|access[ _-]?key|credential)s?\b"
    r"(\s*(?:[:=]|\bis\b)\s*)([^\s,;]{4,})")
_THAI_LABELLED = re.compile(r"(รหัสผ่าน|พาสเวิร์ด|รหัสลับ)(\s*(?:[:=]|คือ)\s*)([^\s,;]{4,})")


def _looks_like_value(value: str) -> bool:
    return (any(c.isdigit() for c in value) or any(c in "!@#$%^&*_+=-/\\" for c in value)
            or (value != value.lower() and value != value.upper()))


def _hide(match: re.Match) -> str:
    if match.group(3) == "[secret]" or not _looks_like_value(match.group(3)):
        return match.group(0)
    return match.group(1) + match.group(2) + "[secret]"


_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")
_KNOWN_KEYS = re.compile(r"\b(?:AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})\b")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")        # three dot-separated parts: the long-token rule skips text with dots
_LONG_TOKEN = re.compile(r"(?<![\w/.-])(?=[A-Za-z0-9_+/=-]*\d)(?=[A-Za-z0-9_+/=-]*[A-Za-z])[A-Za-z0-9_+/=-]{32,}(?![\w/.-])")
_PHONE = re.compile(r"(?<![\w-])(?:\+?66|0)[ -]?\d{1,2}[ -]?\d{3}[ -]?\d{3,4}(?![\w-])")
_CARD = re.compile(r"(?<![\w-])(?:\d[ -]?){13,19}(?![\w-])")
_WINDOWS_USER = re.compile(r"(?i)\b([A-Z]:\\Users\\)[^\\\s]+")


def scrub(text: str) -> str:
    text = _PRIVATE_KEY.sub("[secret]", text)
    text = _BEARER.sub("Bearer [secret]", text)
    text = _KNOWN_KEYS.sub("[secret]", text)
    text = _JWT.sub("[secret]", text)
    text = _LABELLED.sub(_hide, text)
    text = _THAI_LABELLED.sub(_hide, text)
    text = _LONG_TOKEN.sub("[secret]", text)
    text = _CARD.sub("[number]", text)
    text = _PHONE.sub("[phone]", text)
    return _WINDOWS_USER.sub(lambda m: m.group(1) + "[user]", text)
