"""What makes a request to a doer believable: a signature, a short life, and a number used once.

A request is ``{approval_id, action_type, args_canonical, args_hash, executor, nonce, expires, mac}``.
The ``mac`` is HMAC-SHA256, with the key of that kind of doer, over every other field.  Only the
control plane's account and that doer's account can read the key, so one doer that is broken into
cannot sign for another, and nothing that does not hold the key can ask.

Keys are files in one folder, one per kind of doer (``accounts.key`` ...).  The setup script
(scripts/ops/windows/setup_executors.ps1) makes the keys and sets who may read them; this module
only reads them and can say who else can.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path

from floormon.approvals import registry

LIFE_SEC = 60                      # a request is good for a minute
SKEW_SEC = 5                       # clocks on one computer, but be exact about it
KEY_BYTES = 32
FIELDS = ("approval_id", "action_type", "args_canonical", "args_hash", "executor", "nonce", "expires")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# Groups that mean "anybody on this computer": a key readable by them is not a key.
BROAD = ("everyone", "users", "authenticated users", "interactive", "network", "domain users")


class ChannelError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _material(request: dict) -> bytes:
    return "\n".join(f"{name}={request[name]}" for name in FIELDS).encode("utf-8")


def sign(request: dict, key: bytes) -> dict:
    """The request with its ``mac``.  The fields must all be there already."""
    if len(key) < KEY_BYTES or any(not isinstance(request.get(f), str) or not request[f] for f in FIELDS):
        raise ChannelError("bad_request")
    return {**{f: request[f] for f in FIELDS},
            "mac": hmac.new(key, _material(request), hashlib.sha256).hexdigest()}


def make_request(row: dict, now: datetime) -> dict:
    """The unsigned request for an approval row that has just been claimed."""
    action = registry.lookup(row["action_type"])
    if action is None:
        raise ChannelError("unknown_action")
    return {"approval_id": row["approval_id"], "action_type": row["action_type"],
            "args_canonical": row["args_canonical"], "args_hash": row["args_hash"],
            "executor": action.executor, "nonce": secrets.token_hex(16),
            "expires": (now + timedelta(seconds=LIFE_SEC)).isoformat()}


def check(request: object, key: bytes, executor: str, now: datetime) -> dict:
    """Everything about the request itself.  Raises ChannelError with the reason."""
    if not isinstance(request, dict) or set(request) != set(FIELDS) | {"mac"}:
        raise ChannelError("bad_request")
    if any(not isinstance(request[f], str) for f in FIELDS) or not isinstance(request["mac"], str):
        raise ChannelError("bad_request")
    if len(request["args_canonical"]) > 8000 or not _HEX32.match(request["approval_id"]) \
            or not _HEX32.match(request["nonce"]) or not _HEX64.match(request["args_hash"]):
        raise ChannelError("bad_request")
    expected = hmac.new(key, _material(request), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), request["mac"].encode("utf-8", "replace")):
        raise ChannelError("bad_mac")
    if request["executor"] != executor:
        raise ChannelError("wrong_executor")
    action = registry.lookup(request["action_type"])
    if action is None or action.executor != executor:
        raise ChannelError("wrong_executor")
    try:
        expires = datetime.fromisoformat(request["expires"])
    except ValueError:
        raise ChannelError("bad_request") from None
    if expires.tzinfo is None:
        raise ChannelError("bad_request")
    if expires <= now:
        raise ChannelError("expired")
    if expires > now + timedelta(seconds=LIFE_SEC + SKEW_SEC):
        raise ChannelError("too_long_lived")                         # not a request this control plane would make
    if hashlib.sha256(request["args_canonical"].encode("ascii", "replace")).hexdigest() != request["args_hash"]:
        raise ChannelError("hash_mismatch")
    return request


class NonceStore:
    """Numbers already seen.  Kept in a file as well, so a restart does not forget them.  An entry
    is only needed until the request it came with has expired."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._seen: dict[str, datetime] = {}
        if self._path and self._path.is_file():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                nonce, _, stamp = line.partition(" ")
                try:
                    self._seen[nonce] = datetime.fromisoformat(stamp)
                except ValueError:
                    continue

    def use(self, nonce: str, expires: datetime, now: datetime) -> bool:
        """True the first time, False if it was seen."""
        with self._lock:
            self._seen = {n: e for n, e in self._seen.items() if e > now}
            if nonce in self._seen:
                return False
            self._seen[nonce] = expires
            if self._path:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(f"{nonce} {expires.isoformat()}\n")
            return True


# ── keys ────────────────────────────────────────────────────────────────────

def key_path(folder: Path, executor: str) -> Path:
    if executor not in registry.EXECUTORS:
        raise ChannelError("unknown_executor")
    return Path(folder) / f"{executor}.key"


def new_key(folder: Path, executor: str) -> Path:
    """Make the key of one doer if there is none.  Never replaces one."""
    path = key_path(folder, executor)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(secrets.token_hex(KEY_BYTES).encode("ascii"))
    except FileExistsError:
        pass
    return path


def read_key(folder: Path, executor: str) -> bytes:
    path = key_path(folder, executor)
    try:
        key = path.read_bytes().strip()
    except OSError:
        raise ChannelError("no_key") from None
    if len(key) < KEY_BYTES * 2 or not re.fullmatch(rb"[0-9a-f]+", key):
        raise ChannelError("bad_key")
    return key


def exposed_to(path: Path) -> list[str]:
    """Names that can read *path* beyond the owner, SYSTEM and administrators (Windows, icacls).
    Empty means the file is private.  If icacls cannot say, the answer is "unknown" (not private)."""
    if os.name != "nt":
        return ["unknown"]
    try:
        out = subprocess.run([os.path.expandvars(r"%SystemRoot%\System32\icacls.exe"), str(path)],
                             capture_output=True, text=True, timeout=15, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ["unknown"]
    found = []
    for line in out.splitlines():
        entry = line.replace(str(path), "", 1).strip()
        if ":" not in entry or entry.lower().startswith(("successfully", "processed")):
            continue
        name = entry.split(":", 1)[0].strip().lower()
        if any(name == broad or name.endswith("\\" + broad) for broad in BROAD):
            found.append(name)
    return found
