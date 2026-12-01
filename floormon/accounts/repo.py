"""Where users and sessions are kept.  MemoryRepo is for tests; see pg_repo.py.

A user is a dict with USER_FIELDS; a session with SESSION_FIELDS.  Times are
timezone-aware datetimes.
"""
from __future__ import annotations

import threading
from datetime import datetime

USER_FIELDS = ("username", "name", "role", "dept", "status", "password_hash",
               "must_change", "created_at", "created_by", "last_login_at")
# Added by migration 202612010003; a database without them has no Google sign-in.
GOOGLE_FIELDS = ("email", "google_sub")
# What update_user may change.
USER_CHANGES = frozenset({"name", "role", "dept", "status", "password_hash",
                          "must_change", "last_login_at", *GOOGLE_FIELDS})
SESSION_FIELDS = ("token_hash", "username", "created_at", "expires_at", "last_seen_at")


class DuplicateUser(Exception):
    pass


class DuplicateEmail(Exception):
    """The e-mail address or Google account already belongs to another user."""


class MemoryRepo:
    google_ready = True

    def __init__(self) -> None:
        self._users: dict[str, dict] = {}
        self._invites: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def check(self) -> None:
        """Raise if the storage cannot be used."""

    invites_ready = True

    def add_invite(self, invite: dict) -> None:
        with self._lock:
            self._invites[invite["token_hash"]] = {**invite, "used_at": None, "revoked": False}

    def get_invite(self, token_hash: str) -> dict | None:
        with self._lock:
            invite = self._invites.get(token_hash)
            return dict(invite) if invite else None

    def revoke_invites(self, username: str) -> None:
        with self._lock:
            for invite in self._invites.values():
                if invite["username"] == username and invite["used_at"] is None:
                    invite["revoked"] = True

    def claim_invite(self, token_hash: str, now: datetime) -> bool:
        """Use a live invitation up.  Only one caller can."""
        with self._lock:
            invite = self._invites.get(token_hash)
            if (invite is None or invite["revoked"] or invite["used_at"] is not None
                    or now >= invite["expires_at"]):
                return False
            invite["used_at"] = now
            return True

    def get_user(self, username: str) -> dict | None:
        with self._lock:
            user = self._users.get(username)
            return dict(user) if user else None

    def list_users(self) -> list[dict]:
        with self._lock:
            return [dict(self._users[k]) for k in sorted(self._users)]

    def find_user(self, field: str, value: str) -> dict | None:
        """The user with this e-mail address or Google account id."""
        if field not in GOOGLE_FIELDS:
            raise ValueError(field)
        with self._lock:
            for user in self._users.values():
                if value and user.get(field) == value:
                    return dict(user)
        return None

    def _check_unique(self, username: str, values: dict) -> None:
        for field in GOOGLE_FIELDS:
            value = values.get(field)
            if value and any(u.get(field) == value and name != username
                             for name, u in self._users.items()):
                raise DuplicateEmail(field)

    def insert_user(self, user: dict) -> None:
        with self._lock:
            if user["username"] in self._users:
                raise DuplicateUser(user["username"])
            self._check_unique(user["username"], user)
            self._users[user["username"]] = {
                k: user.get(k) for k in (*USER_FIELDS, *GOOGLE_FIELDS)}

    def update_user(self, username: str, **changes) -> None:
        if set(changes) - USER_CHANGES:
            raise ValueError(f"cannot change {sorted(set(changes) - USER_CHANGES)}")
        with self._lock:
            if username in self._users:
                self._check_unique(username, changes)
                self._users[username].update(changes)

    def insert_session(self, session: dict) -> None:
        with self._lock:
            self._sessions[session["token_hash"]] = {k: session[k] for k in SESSION_FIELDS}

    def get_session(self, token_hash: str) -> dict | None:
        with self._lock:
            session = self._sessions.get(token_hash)
            return dict(session) if session else None

    def touch_session(self, token_hash: str, when: datetime) -> None:
        with self._lock:
            if token_hash in self._sessions:
                self._sessions[token_hash]["last_seen_at"] = when

    def delete_session(self, token_hash: str) -> None:
        with self._lock:
            self._sessions.pop(token_hash, None)

    def delete_user_sessions(self, username: str, keep: str | None = None) -> None:
        with self._lock:
            for key in [k for k, s in self._sessions.items()
                        if s["username"] == username and k != keep]:
                del self._sessions[key]

    def user_sessions(self, username: str) -> list[dict]:
        """Oldest first."""
        with self._lock:
            found = [dict(s) for s in self._sessions.values() if s["username"] == username]
        return sorted(found, key=lambda s: s["created_at"])

    def delete_expired(self, now: datetime) -> None:
        with self._lock:
            for key in [k for k, s in self._sessions.items() if s["expires_at"] <= now]:
                del self._sessions[key]
