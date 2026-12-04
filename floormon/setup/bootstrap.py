"""The bootstrap token: how the first owner is made from the web page, once.

While the system has no active owner, whoever runs the server can ask for a token
(``python -m floormon.setup.cli new-token``).  The token is written to a file that only the account
that made it can read; the command prints the path and when it runs out, never the token.  The person
who set the server up reads the file and types the token into the first-run page together with the
owner's name and password.  A right token makes the owner and the file is deleted; from then on the
page refuses, because there is an owner.

Rules: the token is 256 random bits; it lives 24 hours; a wrong, used or old token is refused with the
same answer; five wrong tries lock claiming for 15 minutes; asking for a new token replaces the old one;
nothing here is used once an active owner exists.  The route (floormon/server/setup_core_api.py) also
takes only a browser on this computer.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

FOLDER = Path(__file__).resolve().parents[2] / "data" / "setup"
LIFE = timedelta(hours=24)
TRIES, LOCK = 5, timedelta(minutes=15)


class SetupError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def restrict(path: Path) -> None:
    """Make *path* readable by the current account only.  On Windows the inherited rights are removed and
    only this account is granted; anywhere else the mode is 0600.  Raises SetupError if that cannot be done."""
    try:
        if os.name == "nt":
            who = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ['USERNAME']}".lstrip("\\")
            icacls = os.path.expandvars(r"%SystemRoot%\System32\icacls.exe")
            subprocess.run([icacls, str(path), "/inheritance:r", "/grant:r", f"{who}:(F)"], capture_output=True,
                           check=True, timeout=20)
        else:
            os.chmod(path, 0o600)
    except (OSError, KeyError, subprocess.SubprocessError):
        raise SetupError("cannot_protect_token", 500) from None


class Bootstrap:
    def __init__(self, accounts: Any, folder: Path | None = None, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 protect: Callable[[Path], None] = restrict,
                 audit: Callable[..., None] = lambda event, **fields: None) -> None:
        self._accounts = accounts
        self._dir = Path(folder) if folder else FOLDER
        self._now = clock
        self._protect = protect
        self._audit = audit
        self._lock = threading.Lock()
        self._fails: list[datetime] = []

    @property
    def path(self) -> Path:
        return self._dir / "bootstrap.token"

    def needs_owner(self) -> bool:
        return not any(u["role"] == "owner" and u["status"] == "active" for u in self._accounts.repo.list_users())

    # ── making a token (the person who runs the server) ─────────────────────

    def issue(self) -> tuple[Path, datetime]:
        """Write a new token file (replacing any old one).  Returns where it is and when it runs out.
        The token itself is never returned."""
        if not self.needs_owner():
            raise SetupError("owner_exists", 409)
        self._dir.mkdir(parents=True, exist_ok=True)
        expires = self._now() + LIFE
        staging = self.path.with_name("bootstrap.token.new")
        staging.write_text(json.dumps({"token": secrets.token_urlsafe(32), "expires": expires.isoformat()}), encoding="utf-8")
        try:
            self._protect(staging)                              # restricted before it gets its real name
            os.replace(staging, self.path)
        except Exception:
            staging.unlink(missing_ok=True)
            raise
        self._audit("setup_token_issued", expires=expires.isoformat())
        return self.path, expires

    # ── claiming it (the first-run page) ────────────────────────────────────

    def _locked(self, now: datetime) -> bool:
        self._fails = [t for t in self._fails if now - t < LOCK]
        return len(self._fails) >= TRIES

    def claim(self, token: object, username: object, name: object, password: object) -> dict:
        """Make the first owner.  The same refusal for a wrong, used, old or missing token."""
        now = self._now()
        with self._lock:
            if not self.needs_owner():
                raise SetupError("owner_exists", 409)
            if self._locked(now):
                raise SetupError("too_many_tries", 429)
            if not self._token_ok(token, now):
                self._fails.append(now)
                self._audit("setup_claim_refused")
                raise SetupError("bad_token", 403)
            self._fails.clear()
            try:
                made = self._accounts.create_first_owner(str(username), str(name), password)
            except Exception as exc:                               # a weak password or a bad name: the token stays
                code = getattr(exc, "code", "bad_request")
                raise SetupError(code, getattr(exc, "status", 400)) from None
            self.path.unlink(missing_ok=True)                      # used: no second claim
            self._audit("setup_owner_claimed", username=made["username"])
            return made

    def _token_ok(self, token: object, now: datetime) -> bool:
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            stored, expires = str(data["token"]), datetime.fromisoformat(data["expires"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return now < expires and hmac.compare_digest(stored.encode("utf-8"), token.encode("utf-8", "replace"))
