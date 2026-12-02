"""The offline recovery code of the owner, and the warning when only one owner is left.

The owner holds a code that was shown once and written down somewhere safe (on paper, not on this
computer).  Only a hash of it is kept.  While a code exists, the owner's password cannot be reset from
the server's command line without it, so a person who can run commands here but is not the owner
cannot quietly take the owner's account.  The code works once: using it burns it and a new one is made.
Five wrong tries in 15 minutes lock it for 15 minutes.

Limits, stated plainly: someone who can edit the database or this file directly is not stopped by
this; that is what the audit log and the separate roles are for (docs/RECOVERY.md).
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.accounts import passwords

FOLDER = Path(__file__).resolve().parents[2] / "data" / "recovery"
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"        # no I, O, 0, 1
GROUPS, GROUP_LEN = 6, 4                              # 24 characters, about 120 bits
TRIES, WINDOW = 5, timedelta(minutes=15)


class RecoveryError(Exception):
    def __init__(self, code: str, status: int = 403) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _shape(code: object) -> str:
    return "".join(str(code or "").upper().split("-")).replace(" ", "")


class RecoveryCode:
    def __init__(self, path: Path | None = None, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._path = Path(path) if path else FOLDER / "owner_code.json"
        self._now = clock

    def _read(self) -> dict:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("hash"), str) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(data), encoding="utf-8")

    def exists(self) -> bool:
        return bool(self._read())

    def make(self, current: object = None) -> str:
        """A new code, shown once.  While one exists, the current one is needed to replace it."""
        if self.exists():
            self.use(current, burn=False)
        text = "".join(secrets.choice(ALPHABET) for _ in range(GROUPS * GROUP_LEN))
        self._write({"hash": passwords.hash_password(text), "made": self._now().isoformat(), "fails": []})
        return "-".join(text[i:i + GROUP_LEN] for i in range(0, len(text), GROUP_LEN))

    def use(self, code: object, burn: bool = True) -> None:
        """Raises RecoveryError unless *code* is the one on file.  *burn* removes it on success."""
        data = self._read()
        if not data:
            raise RecoveryError("no_code", 404)
        now = self._now()
        fails = [f for f in data.get("fails", []) if _recent(f, now)]
        if len(fails) >= TRIES:
            raise RecoveryError("locked", 429)
        text = _shape(code)
        if len(text) != GROUPS * GROUP_LEN or not passwords.verify_password(text, data["hash"]):
            fails.append(now.isoformat())
            self._write({**data, "fails": fails})
            raise RecoveryError("wrong_code")
        if burn:
            try:
                self._path.unlink()
            except OSError:
                raise RecoveryError("not_burned", 500) from None
        elif fails:
            self._write({**data, "fails": []})


def _recent(stamp: object, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(str(stamp)) < WINDOW
    except ValueError:
        return False


def owners(accounts: Any) -> dict:
    """How many owners can sign in.  One is a warning: if that account is lost, so is the owner's say."""
    active = [u for u in accounts.list_users() if u["role"] == "owner" and u["status"] == "active"]
    return {"active_owners": len(active), "warn_single_owner": len(active) < 2}


def reset_owner(accounts: Any, recovery: RecoveryCode, username: str, code: object, password: str) -> None:
    """Reset an owner's password.  While a recovery code exists it is needed, and it is used up."""
    name = str(username).strip().lower()
    user = accounts.repo.get_user(name)
    if user is None:
        raise RecoveryError("unknown_user", 404)
    guarded = user["role"] == "owner" and recovery.exists()
    if guarded:
        recovery.use(code, burn=False)             # right code first, so a weak new password does not burn it
    accounts.recover_password(name, password)
    if guarded:
        recovery.use(code)                         # used up: make a new one afterwards


def needs_code(accounts: Any, recovery: RecoveryCode, username: str) -> bool:
    user = accounts.repo.get_user(str(username).strip().lower())
    return bool(user and user["role"] == "owner" and recovery.exists())

