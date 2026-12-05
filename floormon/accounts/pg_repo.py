"""Users and sessions in PostgreSQL (fm_user, fm_session), through PgStore's pool."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.errors import UniqueViolation

from floormon.accounts.repo import (GOOGLE_FIELDS, SESSION_FIELDS, USER_CHANGES, USER_FIELDS,
                                    DuplicateEmail, DuplicateUser)

_SESSION_COLUMNS = ", ".join(SESSION_FIELDS)


class PgRepo:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._google: bool | None = None
        self._invites = False

    @property
    def invites_ready(self) -> bool:
        """Whether migration 202612010006 is applied.  Asked again until it is."""
        if not self._invites:
            self._invites = bool(self._rows("SELECT to_regclass('fm_invite') AS t")[0]["t"])
        return self._invites

    def add_invite(self, invite: dict) -> None:
        self._run("INSERT INTO fm_invite (token_hash, username, created_by, created_at, expires_at)"
                  " VALUES (%s, %s, %s, %s, %s)",
                  tuple(invite[k] for k in ("token_hash", "username", "created_by", "created_at",
                                            "expires_at")))

    def get_invite(self, token_hash: str) -> dict | None:
        rows = self._rows("SELECT * FROM fm_invite WHERE token_hash = %s", (token_hash,))
        return rows[0] if rows else None

    def revoke_invites(self, username: str) -> None:
        self._run("UPDATE fm_invite SET revoked = true WHERE username = %s AND used_at IS NULL",
                  (username,))

    def claim_invite(self, token_hash: str, now: datetime) -> bool:
        """Use a live invitation up.  Only one caller can."""
        return bool(self._rows(
            "UPDATE fm_invite SET used_at = %s WHERE token_hash = %s AND used_at IS NULL"
            " AND NOT revoked AND expires_at > %s RETURNING username", (now, token_hash, now)))

    @property
    def google_ready(self) -> bool:
        """Whether migration 202612010003 is applied.  Asked again until it is."""
        if not self._google:
            rows = self._rows(
                "SELECT count(*) AS n FROM information_schema.columns"
                " WHERE table_name = 'fm_user' AND column_name = ANY(%s)", (list(GOOGLE_FIELDS),))
            self._google = rows[0]["n"] == len(GOOGLE_FIELDS)
        return self._google

    def _fields(self) -> tuple[str, ...]:
        return (*USER_FIELDS, *GOOGLE_FIELDS) if self.google_ready else USER_FIELDS

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._pool.connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def _run(self, sql: str, params: tuple = ()) -> None:
        with self._pool.connection() as conn:
            conn.execute(sql, params)

    def check(self) -> None:
        """Raise if the tables are missing or not granted to this role."""
        self._rows(f"SELECT {', '.join(USER_FIELDS)} FROM fm_user LIMIT 0")  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
        self._rows(f"SELECT {_SESSION_COLUMNS} FROM fm_session LIMIT 0")  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608

    def get_user(self, username: str) -> dict | None:
        rows = self._rows(
            f"SELECT {', '.join(self._fields())} FROM fm_user WHERE username = %s", (username,))  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
        return rows[0] if rows else None

    def find_user(self, field: str, value: str) -> dict | None:
        """The user with this e-mail address or Google account id."""
        if field not in GOOGLE_FIELDS:
            raise ValueError(field)
        if not value or not self.google_ready:
            return None
        rows = self._rows(
            f"SELECT {', '.join(self._fields())} FROM fm_user WHERE {field} = %s", (value,))  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
        return rows[0] if rows else None

    def list_users(self) -> list[dict]:
        return self._rows(f"SELECT {', '.join(self._fields())} FROM fm_user ORDER BY username")  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608

    def insert_user(self, user: dict) -> None:
        fields = self._fields()
        marks = ", ".join(["%s"] * len(fields))
        try:
            rows = self._rows(
                f"INSERT INTO fm_user ({', '.join(fields)}) VALUES ({marks})"  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
                " ON CONFLICT (username) DO NOTHING RETURNING username",
                tuple(user.get(k) for k in fields))
        except UniqueViolation:
            raise DuplicateEmail(user["username"]) from None
        if not rows:
            raise DuplicateUser(user["username"])

    def update_user(self, username: str, **changes: Any) -> None:
        if set(changes) - USER_CHANGES:
            raise ValueError(f"cannot change {sorted(set(changes) - USER_CHANGES)}")
        if not changes:
            return
        # Column names come from USER_CHANGES only; values are parameters.
        sets = ", ".join(f"{name} = %s" for name in changes)
        try:
            self._run(f"UPDATE fm_user SET {sets} WHERE username = %s",  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
                      (*changes.values(), username))
        except UniqueViolation:
            raise DuplicateEmail(username) from None

    def insert_session(self, session: dict) -> None:
        marks = ", ".join(["%s"] * len(SESSION_FIELDS))
        self._run(f"INSERT INTO fm_session ({_SESSION_COLUMNS}) VALUES ({marks})",  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
                  tuple(session[k] for k in SESSION_FIELDS))

    def get_session(self, token_hash: str) -> dict | None:
        rows = self._rows(f"SELECT {_SESSION_COLUMNS} FROM fm_session WHERE token_hash = %s",  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
                          (token_hash,))
        return rows[0] if rows else None

    def touch_session(self, token_hash: str, when: datetime) -> None:
        self._run("UPDATE fm_session SET last_seen_at = %s WHERE token_hash = %s",
                  (when, token_hash))

    def delete_session(self, token_hash: str) -> None:
        self._run("DELETE FROM fm_session WHERE token_hash = %s", (token_hash,))

    def delete_user_sessions(self, username: str, keep: str | None = None) -> None:
        self._run("DELETE FROM fm_session WHERE username = %s AND token_hash IS DISTINCT FROM %s",
                  (username, keep))

    def user_sessions(self, username: str) -> list[dict]:
        return self._rows(f"SELECT {_SESSION_COLUMNS} FROM fm_session WHERE username = %s"  # column names come from fixed field tuples and a checked field name; values are parameters  # nosec B608
                          " ORDER BY created_at", (username,))

    def delete_expired(self, now: datetime) -> None:
        self._run("DELETE FROM fm_session WHERE expires_at <= %s", (now,))
