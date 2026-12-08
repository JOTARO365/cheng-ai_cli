"""The real Google Workspace directory, READ ONLY (T-43).

Scopes asked for — the least that works, written here so a reviewer can compare them with what is granted:
    https://www.googleapis.com/auth/admin.directory.user.readonly
    https://www.googleapis.com/auth/admin.directory.group.readonly
Nothing else.  Changing calls (create, suspend, reset, unlock, groups) raise `not_enabled`: they need a decision of the owner, the write scopes, and a
test domain; none of that exists yet.  The token comes from `token_for(scopes)`, supplied by the caller; this file holds no key and never logs a token.
All HTTP goes through `transport(method, url, headers, params)` so tests use a fake and the SSRF guard can wrap the real one."""
from __future__ import annotations

from typing import Any, Callable
from urllib.parse import quote

from floormon.google.directory import DirectoryAdmin, DirectoryError, User, check_email

SCOPES_READONLY = ("https://www.googleapis.com/auth/admin.directory.user.readonly", "https://www.googleapis.com/auth/admin.directory.group.readonly")
BASE = "https://admin.googleapis.com/admin/directory/v1"
PAGES_MAX = 50


class RealGoogleAdmin(DirectoryAdmin):
    def __init__(self, *, domain: str, token_for: Callable[[tuple[str, ...]], str], transport: Callable[[str, str, dict, dict], tuple[int, Any]], enabled: bool = False) -> None:
        self._domain, self._token_for, self._http, self._enabled = domain, token_for, transport, enabled

    def _get(self, path: str, params: dict) -> Any:
        if not self._enabled:
            raise DirectoryError("not_enabled")                   # a person turns this on; it is never on by default
        pages: list[Any] = []
        token = ""
        for _ in range(PAGES_MAX):
            q = {**params, **({"pageToken": token} if token else {})}
            status, body = self._http("GET", BASE + path, {"Authorization": "Bearer " + self._token_for(SCOPES_READONLY)}, q)
            if status in (401, 403):
                raise DirectoryError("not_allowed_by_google")
            if status == 404:
                return None
            if status != 200 or not isinstance(body, dict):
                raise DirectoryError("directory_unavailable")
            pages.append(body)
            token = body.get("nextPageToken") or ""
            if not token:
                return pages
        raise DirectoryError("too_many_pages")

    @staticmethod
    def _user(row: dict) -> User:
        return User(email=str(row.get("primaryEmail", "")).lower(), name=str((row.get("name") or {}).get("fullName", "")),
                    suspended=bool(row.get("suspended")), is_admin=bool(row.get("isAdmin")) or bool(row.get("isDelegatedAdmin")),
                    is_super_admin=bool(row.get("isAdmin")))                       # Google's isAdmin is the super administrator flag

    def list_users(self) -> list[User]:
        pages = self._get("/users", {"domain": self._domain, "maxResults": 200, "projection": "basic"}) or []
        return sorted((self._user(r) for p in pages for r in p.get("users", [])), key=lambda u: u.email)

    def get_user(self, email: str) -> User | None:
        pages = self._get("/users/" + quote(check_email(email), safe=""), {"projection": "basic"})
        return self._user(pages[0]) if pages else None

    def list_groups(self) -> list[str]:
        pages = self._get("/groups", {"domain": self._domain, "maxResults": 200}) or []
        return sorted(str(r.get("email", "")).lower() for p in pages for r in p.get("groups", []))

    def group_members(self, group: str) -> list[str]:
        pages = self._get("/groups/" + quote(check_email(group), safe="") + "/members", {"maxResults": 200}) or []
        return sorted(str(r.get("email", "")).lower() for p in pages for r in p.get("members", []))

    def _no(self, *a: Any) -> Any:
        raise DirectoryError("not_enabled")

    create_user = suspend_user = unsuspend_user = reset_password = unlock_user = set_groups = _no          # type: ignore[assignment]
