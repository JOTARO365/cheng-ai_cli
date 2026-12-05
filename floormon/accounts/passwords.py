"""Password hashing (scrypt from the standard library) and the password rules."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import unicodedata

# One of the OWASP scrypt settings that needs little memory (16 MB) per check.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 5
_MAXMEM = 64 * 1024 * 1024
_KEY_BYTES = 32

MIN_LENGTH = 10
MAX_LENGTH = 128

_COMMON = frozenset({
    "password12", "password123", "password1234", "1234567890", "12345678901", "123456789012",
    "qwertyuiop", "qwerty12345", "iloveyou123", "admin12345", "administrator", "welcome123",
    "vissanic123", "vissanix123", "letmein1234", "abcd123456", "1q2w3e4r5t", "passw0rd123", "changeme123",
})

# Hashing is memory-hungry on purpose: only a few at a time on this machine.
_slots = threading.Semaphore(2)


def normalize(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def problem(password: object, username: str = "") -> str:
    """Why a new password is not acceptable ("" = fine).  Codes, not sentences."""
    if not isinstance(password, str):
        return "password_missing"
    password = normalize(password)
    if len(password) < MIN_LENGTH:
        return "password_short"
    if len(password) > MAX_LENGTH:
        return "password_long"
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        return "password_missing"
    folded = password.casefold()
    if username and username.casefold() in folded:
        return "password_has_username"
    if folded in _COMMON or len(set(folded)) < 4:
        return "password_common"
    return ""


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _slots:
        return hashlib.scrypt(normalize(password).encode("utf-8", errors="replace"), salt=salt,
                              n=n, r=r, p=p, maxmem=_MAXMEM, dklen=_KEY_BYTES)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = _derive(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return "$".join(("scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
                     base64.b64encode(salt).decode(), base64.b64encode(key).decode()))


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(key, validate=True)
        actual = _derive(password, base64.b64decode(salt, validate=True), int(n), int(r), int(p))
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


# Checked when there is no such user, so that the reply takes as long as a wrong password.
DUMMY_HASH = hash_password(secrets.token_urlsafe(24))
