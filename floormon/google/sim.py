"""An in-memory Google directory.  It keeps a call log (names and emails, never passwords) so tests can prove what was and was not asked of it."""
from __future__ import annotations

import dataclasses
import secrets

from floormon.google.directory import DirectoryAdmin, DirectoryError, User, check_email


class GoogleAdminSim(DirectoryAdmin):
    def __init__(self, users: list[User] | None = None, groups: dict[str, list[str]] | None = None) -> None:
        self.users: dict[str, User] = {u.email: u for u in (users or [])}
        self.groups: dict[str, set[str]] = {g: set(m) for g, m in (groups or {}).items()}
        for u in self.users.values():
            for g in u.groups:
                self.groups.setdefault(g, set()).add(u.email)
        self.calls: list[tuple[str, str]] = []
        self.fail_next: str = ""

    def _note(self, what: str, who: str) -> None:
        self.calls.append((what, who))
        if self.fail_next == what:
            self.fail_next = ""
            raise DirectoryError("directory_unavailable")

    def _get(self, email: str) -> User:
        user = self.users.get(check_email(email))
        if user is None:
            raise DirectoryError("no_such_user")
        return user

    def list_users(self) -> list[User]:
        self._note("list_users", "")
        return sorted(self.users.values(), key=lambda u: u.email)

    def get_user(self, email: str) -> User | None:
        self._note("get_user", email)
        return self.users.get(check_email(email))

    def list_groups(self) -> list[str]:
        self._note("list_groups", "")
        return sorted(self.groups)

    def group_members(self, group: str) -> list[str]:
        self._note("group_members", group)
        return sorted(self.groups.get(group, ()))

    def create_user(self, email: str, name: str) -> str:
        self._note("create_user", email)
        if check_email(email) in self.users:
            raise DirectoryError("user_exists")
        self.users[email] = User(email, name)
        return "Tmp-" + secrets.token_urlsafe(12)

    def suspend_user(self, email: str) -> None:
        self._note("suspend_user", email)
        user = self._get(email)
        self.users[email] = dataclasses.replace(user, suspended=True)

    def unsuspend_user(self, email: str) -> None:
        self._note("unsuspend_user", email)
        self.users[email] = dataclasses.replace(self._get(email), suspended=False)

    def reset_password(self, email: str) -> str:
        self._note("reset_password", email)
        self._get(email)
        return "Tmp-" + secrets.token_urlsafe(12)

    def unlock_user(self, email: str) -> None:
        self._note("unlock_user", email)
        self.users[email] = dataclasses.replace(self._get(email), locked=False)

    def set_groups(self, email: str, groups: list[str]) -> None:
        self._note("set_groups", email)
        user = self._get(email)
        for g in groups:
            check_email(g)
        for members in self.groups.values():
            members.discard(email)
        for g in groups:
            self.groups.setdefault(g, set()).add(email)
        self.users[email] = dataclasses.replace(user, groups=tuple(sorted(groups)))
