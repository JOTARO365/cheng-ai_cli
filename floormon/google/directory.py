"""What the account lifecycle needs from a directory (T-43/T-44).  One interface, two implementations: `GoogleAdminSim` (all tests) and `RealGoogleAdmin`
(read-only until a person with a test domain turns more on).  The interface never returns a password it did not create, and a password it created
is returned once, to the caller, and not kept."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

EMAIL = re.compile(r"[a-z0-9][a-z0-9._+-]{0,63}@[a-z0-9][a-z0-9.-]{0,120}\.[a-z]{2,}")
GROUP = EMAIL


class DirectoryError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class User:
    email: str
    name: str
    suspended: bool = False
    is_admin: bool = False                  # any administrator
    is_super_admin: bool = False            # the account nothing here may touch
    groups: tuple[str, ...] = ()
    locked: bool = False                    # a login challenge or lockout that "unlock" clears


def check_email(value: object) -> str:
    if not isinstance(value, str) or not EMAIL.fullmatch(value.lower()) or value != value.lower():
        raise DirectoryError("bad_email")
    return value


class DirectoryAdmin(ABC):
    # ── read ────────────────────────────────────────────────────────────────
    @abstractmethod
    def list_users(self) -> list[User]: ...

    @abstractmethod
    def get_user(self, email: str) -> User | None: ...

    @abstractmethod
    def list_groups(self) -> list[str]: ...

    @abstractmethod
    def group_members(self, group: str) -> list[str]: ...

    # ── change (the lifecycle decides whether it may be called; these only do) ──
    @abstractmethod
    def create_user(self, email: str, name: str) -> str:
        """Returns a one-time password the user must change at first sign-in."""

    @abstractmethod
    def suspend_user(self, email: str) -> None: ...

    @abstractmethod
    def unsuspend_user(self, email: str) -> None: ...

    @abstractmethod
    def reset_password(self, email: str) -> str:
        """Returns a new one-time password."""

    @abstractmethod
    def unlock_user(self, email: str) -> None: ...

    @abstractmethod
    def set_groups(self, email: str, groups: list[str]) -> None: ...
