"""Users, roles, sessions and the rules around them (AF §5.21).

Roles: owner > it_admin > it_staff, dept_member, guest.  An owner manages
everyone; an it_admin manages only the three lower roles.  Nobody changes their
own role or disables themselves, and the last active owner stays.  Disabling,
changing a role or resetting a password ends that user's sessions.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.accounts import passwords
from floormon.accounts.repo import DuplicateEmail, DuplicateUser

ROLES = ("owner", "it_admin", "it_staff", "dept_member", "guest")
IT_ROLES = frozenset({"owner", "it_admin", "it_staff"})
ADMIN_ROLES = frozenset({"owner", "it_admin"})
DEPARTMENTS = ("it", "management", "sales", "accounting", "purchasing", "hr", "production")

USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")
NAME_MAX = 64
EMAIL = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+")
NO_PASSWORD = "!"            # matches no password: this account signs in with Google only

SESSION_LIFETIME = timedelta(hours=12)
SESSION_IDLE = timedelta(hours=2)
TOUCH_EVERY = timedelta(seconds=60)
SESSIONS_PER_USER = 10
INVITE_LIFETIME = timedelta(hours=72)
INVITED_ROLE = "dept_member"      # a link never sets up an account that can change things

FAILS_BEFORE_LOCK = 5
LOCK_SEC = 900.0
GLOBAL_FAILS_PER_MINUTE = 30     # for each place attempts come from
ALL_FAILS_PER_MINUTE = 120       # for all of them together
NAME_FAILS = 50                  # on one name within LOCK_SEC: stops guessing it from many machines
TRACKED_MAX = 1000
RUNNING_MAX = 4          # password checks at once: each is slow and holds a thread

_CONTROL = re.compile(r"[\x00-\x1f\x7f  ]+")


class AccountError(Exception):
    """A refused request: *code* is shown to the user as a translated sentence."""

    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", errors="replace")).hexdigest()


def public_user(user: dict) -> dict:
    """A user without anything secret."""
    last = user.get("last_login_at")
    return {"username": user["username"], "name": user["name"], "role": user["role"],
            "dept": user.get("dept") or "", "status": user["status"],
            "email": user.get("email") or "", "google_linked": bool(user.get("google_sub")),
            "must_change": bool(user["must_change"]),
            "last_login": last.isoformat() if last else ""}


class AccountService:
    def __init__(
        self,
        repo: Any,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.repo = repo
        self._now = now
        self._monotonic = monotonic
        self._guard = threading.Lock()          # lock-out counters
        self._admin = threading.Lock()          # one user change at a time
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self._recent: list[tuple[float, str]] = []          # (when, from where)
        self._by_name: dict[str, list[float]] = {}
        self._running: dict[str, int] = {}

    # ── lock-out ────────────────────────────────────────────────────────────

    def _begin(self, key: str, source: str, name: str) -> None:
        """Reserve one attempt.  Attempts still running count as possible failures,
        otherwise many sent at once would all pass before any is counted.

        Wrong passwords are counted for the machine they came from, so that another
        machine cannot lock a person out of their own."""
        now = self._monotonic()
        with self._guard:
            self._recent = [(t, s) for t, s in self._recent if now - t < 60]
            running = sum(self._running.values())
            fails = sum(now - t < LOCK_SEC for t in self._fails.get(key, []))
            if (self._locked.get(key, 0) > now
                    or fails + self._running.get(key, 0) >= FAILS_BEFORE_LOCK
                    or sum(s == source for _, s in self._recent) + running >= GLOBAL_FAILS_PER_MINUTE
                    or len(self._recent) + running >= ALL_FAILS_PER_MINUTE
                    # Not at the server itself: the owner can always get in there.
                    or (source not in ("", "signed-in")
                        and sum(now - t < LOCK_SEC for t in self._by_name.get(name, [])) >= NAME_FAILS)
                    or running >= RUNNING_MAX):
                raise AccountError("too_many_attempts", 429)
            self._running[key] = self._running.get(key, 0) + 1

    def _end(self, key: str) -> None:
        with self._guard:
            left = self._running.pop(key, 1) - 1
            if left > 0:
                self._running[key] = left

    def _failed(self, key: str, source: str, name: str) -> None:
        now = self._monotonic()
        with self._guard:
            self._recent.append((now, source))
            self._by_name[name] = [t for t in self._by_name.pop(name, []) if now - t < LOCK_SEC] + [now]
            fails = [t for t in self._fails.pop(key, []) if now - t < LOCK_SEC] + [now]
            if len(fails) >= FAILS_BEFORE_LOCK:
                self._locked[key] = now + LOCK_SEC
                fails = []
            self._fails[key] = fails
            for table in (self._fails, self._locked, self._by_name):
                while len(table) > TRACKED_MAX:
                    table.pop(next(iter(table)))

    def _succeeded(self, key: str) -> None:
        with self._guard:
            self._fails.pop(key, None)
            self._locked.pop(key, None)

    def _unlock(self, name: str) -> None:
        """Clear a name's counted failures from every place (a new password was set)."""
        with self._guard:
            self._by_name.pop(name, None)
            for table in (self._fails, self._locked):
                for key in [k for k in table if k.partition("\n")[2] == name]:
                    table.pop(key)

    def _check_password(self, username: str, password: object, source: str = "") -> dict:
        """The active user with this password, counting failures.  Same reply for
        an unknown name, a wrong password and a disabled account."""
        name = username[:64]
        key = f"{source}\n{name}"
        self._begin(key, source, name)
        try:
            user = self.repo.get_user(username) if USERNAME.fullmatch(username) else None
            usable = isinstance(password, str) and 0 < len(password) <= passwords.MAX_LENGTH
            matched = passwords.verify_password(
                password if usable else "",
                # A Google-only account must take as long to refuse as any other.
                user["password_hash"] if user and user["password_hash"] != NO_PASSWORD
                else passwords.DUMMY_HASH)
            if not (user and usable and matched and user["status"] == "active"
                    and user["password_hash"] != NO_PASSWORD):
                self._failed(key, source, name)
                raise AccountError("invalid_login", 401)
            self._succeeded(key)
            return user
        finally:
            self._end(key)

    def confirm_password(self, username: object, password: object) -> None:
        """Ask a signed-in person for their password again (a step-up).  Counts failures like a
        sign-in does; starts no session.  AccountError when it is wrong."""
        self._check_password(str(username or "").strip().lower(), password, source="signed-in")

    # ── sessions ────────────────────────────────────────────────────────────

    def _new_session(self, username: str) -> str:
        now = self._now()
        token = secrets.token_urlsafe(32)
        self.repo.delete_expired(now)
        existing = self.repo.user_sessions(username)
        for old in existing[: max(0, len(existing) - SESSIONS_PER_USER + 1)]:
            self.repo.delete_session(old["token_hash"])
        self.repo.insert_session({
            "token_hash": _hash_token(token), "username": username, "created_at": now,
            "expires_at": now + SESSION_LIFETIME, "last_seen_at": now})
        return token

    def login(self, username: object, password: object, source: str = "") -> tuple[str, dict]:
        """(cookie value, user).  AccountError when refused.  *source* is the address of the
        machine asking; "" for this computer."""
        name = str(username or "").strip().lower()
        user = self._check_password(name, password, source)
        self.repo.update_user(name, last_login_at=self._now())
        return self._new_session(name), public_user(self.repo.get_user(name))

    def session(self, token: str | None) -> dict | None:
        """The signed-in user of a cookie value, or None."""
        if not token or len(token) > 200:
            return None
        token_hash = _hash_token(token)
        session = self.repo.get_session(token_hash)
        if session is None:
            return None
        now = self._now()
        user = self.repo.get_user(session["username"])
        if (now >= session["expires_at"] or now - session["last_seen_at"] >= SESSION_IDLE
                or user is None or user["status"] != "active"):
            self.repo.delete_session(token_hash)
            return None
        if now - session["last_seen_at"] >= TOUCH_EVERY:
            self.repo.touch_session(token_hash, now)
        return {**public_user(user), "session_id": token_hash[:16],
                "since": session["created_at"].isoformat()}

    def logout(self, token: str | None) -> None:
        if token:
            self.repo.delete_session(_hash_token(token))

    def change_password(self, token: str | None, current: object, new: object) -> str:
        """Change one's own password; every session ends and a new one is returned."""
        who = self.session(token)
        if who is None:
            raise AccountError("unauthorized", 401)
        name = who["username"]
        try:
            self._check_password(name, current, source="signed-in")
        except AccountError as exc:
            raise AccountError("wrong_password", 403) if exc.status == 401 else exc
        why = passwords.problem(new, name)
        if why:
            raise AccountError(why)
        if passwords.normalize(new) == passwords.normalize(current):
            raise AccountError("password_unchanged")
        self.repo.update_user(name, password_hash=passwords.hash_password(new), must_change=False)
        self.repo.delete_user_sessions(name)
        return self._new_session(name)

    # ── signing in with Google ──────────────────────────────────────────────

    def login_google(self, claims: dict) -> tuple[str, dict]:
        """(cookie value, user) for a verified Google ID token.

        Invite only: the first sign-in needs a user whose e-mail address an
        administrator entered, and binds that Google account to it.  Later ones
        match the Google account id, never the address alone.
        """
        if not self.repo.google_ready:
            raise AccountError("google_off", 403)
        sub = claims["sub"]
        email = str(claims.get("email") or "").strip().lower()
        with self._admin:
            user = self.repo.find_user("google_sub", sub)
            if user is None:
                verified = claims.get("email_verified") in (True, "true")
                # Google speaks for gmail.com and for Workspace domains (hd) only.
                if not (verified and (email.endswith("@gmail.com") or claims.get("hd"))):
                    raise AccountError("google_not_verified", 403)
                user = self.repo.find_user("email", email)
                if user is None or user.get("google_sub") or user["status"] != "active":
                    raise AccountError("google_not_invited", 403)
                changes = {"google_sub": sub}
                if user["must_change"]:          # the temporary password is not needed now
                    changes.update(password_hash=NO_PASSWORD, must_change=False)
                self.repo.update_user(user["username"], **changes)
            elif user["status"] != "active":
                raise AccountError("google_not_invited", 403)
            name = user["username"]
            if self.repo.get_user(name)["must_change"]:
                self.repo.update_user(name, password_hash=NO_PASSWORD, must_change=False)
            self.repo.update_user(name, last_login_at=self._now())
        return self._new_session(name), public_user(self.repo.get_user(name))

    # ── managing users ──────────────────────────────────────────────────────

    def _clean_email(self, value: object) -> str | None:
        if value in ("", None):
            return None
        if not isinstance(value, str):
            raise AccountError("bad_email")
        email = value.strip().lower()
        if not email:
            return None
        if len(email) > 254 or not EMAIL.fullmatch(email):
            raise AccountError("bad_email")
        if not self.repo.google_ready:
            raise AccountError("google_off")
        return email

    def set_email(self, username: str, email: object) -> None:
        """For the command line only: invite an existing user to sign in with Google."""
        name = str(username).strip().lower()
        with self._admin:
            if self.repo.get_user(name) is None:
                raise AccountError("unknown_user", 404)
            cleaned = self._clean_email(email)
            if not self.repo.google_ready:
                raise AccountError("google_off")
            try:
                self.repo.update_user(name, email=cleaned, google_sub=None)
            except DuplicateEmail:
                raise AccountError("email_taken", 409) from None

    @staticmethod
    def _clean_name(value: object) -> str:
        name = _CONTROL.sub(" ", value).strip() if isinstance(value, str) else ""
        if not name or len(name) > NAME_MAX:
            raise AccountError("bad_name")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            raise AccountError("bad_name") from None
        return name

    @staticmethod
    def _clean_role(role: object, dept: object) -> tuple[str, str | None]:
        if role not in ROLES:
            raise AccountError("bad_role")
        if dept in ("", None):
            if role == "dept_member":
                raise AccountError("dept_required")
            return role, None
        if dept not in DEPARTMENTS:
            raise AccountError("bad_dept")
        return role, dept

    @staticmethod
    def _may_manage(actor: dict, *roles: str) -> None:
        if actor["role"] == "owner":
            return
        if actor["role"] == "it_admin" and not ADMIN_ROLES.intersection(roles):
            return
        raise AccountError("forbidden", 403)

    def list_users(self) -> list[dict]:
        return [public_user(u) for u in self.repo.list_users()]

    def has_users(self) -> bool:
        return bool(self.repo.list_users())

    def _insert(self, username: str, name: str, role: str, dept: str | None,
                password: str, created_by: str, must_change: bool,
                email: str | None = None) -> dict:
        if not USERNAME.fullmatch(username):
            raise AccountError("bad_username")
        if email and password in ("", None):
            hashed, must_change = NO_PASSWORD, False
        else:
            why = passwords.problem(password, username)
            if why:
                raise AccountError(why)
            hashed = passwords.hash_password(password)
        user = {"username": username, "name": name, "role": role, "dept": dept,
                "status": "active", "password_hash": hashed,
                "must_change": must_change, "created_at": self._now(),
                "created_by": created_by, "last_login_at": None,
                "email": email, "google_sub": None}
        try:
            self.repo.insert_user(user)
        except DuplicateUser:
            raise AccountError("username_taken", 409) from None
        except DuplicateEmail:
            raise AccountError("email_taken", 409) from None
        return public_user(user)

    def create_first_owner(self, username: str, name: str, password: str) -> dict:
        """For the command line only: works while no active owner exists."""
        with self._admin:
            if any(u["role"] == "owner" and u["status"] == "active"
                   for u in self.repo.list_users()):
                raise AccountError("owner_exists", 409)
            return self._insert(str(username).strip().lower(), self._clean_name(name),
                                "owner", "it", password, "cli", must_change=False)

    def recover_password(self, username: str, password: str) -> None:
        """For the command line only (whoever can run it already controls the server)."""
        name = str(username).strip().lower()
        if self.repo.get_user(name) is None:
            raise AccountError("unknown_user", 404)
        why = passwords.problem(password, name)
        if why:
            raise AccountError(why)
        self.repo.update_user(name, password_hash=passwords.hash_password(password),
                              must_change=False, status="active")
        self.repo.delete_user_sessions(name)
        self._unlock(name)

    def create_user(self, actor: dict, *, username: object, name: object, role: object,
                    dept: object, password: object, email: object = None) -> dict:
        """*password* is temporary: the user must change it at the first sign-in.
        With a Google e-mail address it may be left empty."""
        role, dept = self._clean_role(role, dept)
        self._may_manage(actor, role)
        with self._admin:
            return self._insert(str(username or "").strip().lower(), self._clean_name(name),
                                role, dept, password, actor["username"], must_change=True,
                                email=self._clean_email(email))

    def update_user(self, actor: dict, username: str, changes: dict) -> tuple[dict, dict]:
        """Change name, role, dept, status or e-mail.  Returns (user, what changed)."""
        if not changes or set(changes) - {"name", "role", "dept", "status", "email"}:
            raise AccountError("bad_request")
        with self._admin:
            user = self.repo.get_user(username)
            if user is None:
                raise AccountError("unknown_user", 404)
            role, dept = self._clean_role(changes.get("role", user["role"]),
                                          changes.get("dept", user.get("dept")))
            status = changes.get("status", user["status"])
            if status not in ("active", "disabled"):
                raise AccountError("bad_request")
            self._may_manage(actor, user["role"], role)
            new = {"role": role, "dept": dept, "status": status,
                   "name": self._clean_name(changes.get("name", user["name"]))}
            if "email" in changes:
                new["email"] = self._clean_email(changes["email"])
            changed = {k: v for k, v in new.items() if v != user.get(k)}
            if "email" in changed:
                if not self.repo.google_ready:
                    raise AccountError("google_off")
                changed["google_sub"] = None          # a new address is bound afresh
            if username == actor["username"] and {"role", "status"} & set(changed):
                raise AccountError("not_yourself", 403)
            loses_owner = (user["role"] == "owner" and user["status"] == "active"
                           and (role != "owner" or status != "active"))
            if loses_owner and sum(u["role"] == "owner" and u["status"] == "active"
                                   for u in self.repo.list_users()) <= 1:
                raise AccountError("last_owner", 409)
            try:
                self.repo.update_user(username, **changed)
            except DuplicateEmail:
                raise AccountError("email_taken", 409) from None
            changed.pop("google_sub", None)
            # Linking one's own Google address must not sign oneself out.
            relinked = "email" in changed and username != actor["username"]
            if relinked or {"role", "dept", "status"} & set(changed):
                self.repo.delete_user_sessions(username)
            if {"role", "status"} & set(changed):
                self._revoke_invites(username)
            return public_user(self.repo.get_user(username)), changed

    def reset_password(self, actor: dict, username: str, password: object) -> None:
        """Give another user a temporary password."""
        with self._admin:
            user = self.repo.get_user(username)
            if user is None:
                raise AccountError("unknown_user", 404)
            if username == actor["username"]:
                raise AccountError("not_yourself", 403)
            self._may_manage(actor, user["role"])
            why = passwords.problem(password, username)
            if why:
                raise AccountError(why)
            self.repo.update_user(username, password_hash=passwords.hash_password(password),
                                  must_change=True)
            self.repo.delete_user_sessions(username)
            self._revoke_invites(username)
            self._unlock(username)

    # ── invitation links ────────────────────────────────────────────────────

    def _revoke_invites(self, username: str) -> None:
        if self.repo.invites_ready:
            self.repo.revoke_invites(username)

    def _need_invites(self) -> None:
        if not self.repo.invites_ready:
            raise AccountError("db_update_needed", 503)

    def create_invite(self, actor: dict, username: str) -> tuple[str, datetime]:
        """(token, expiry) of a new one-time link.  Earlier links of the user stop working."""
        with self._admin:
            user = self.repo.get_user(username)
            if user is None:
                raise AccountError("unknown_user", 404)
            self._may_manage(actor, user["role"])
            if user["role"] != INVITED_ROLE:
                raise AccountError("invite_staff_only", 409)
            if user["status"] != "active":
                raise AccountError("user_disabled", 409)
            self._need_invites()
            now = self._now()
            token = secrets.token_urlsafe(32)
            self.repo.revoke_invites(username)
            self.repo.add_invite({
                "token_hash": _hash_token(token), "username": username,
                "created_by": actor["username"], "created_at": now,
                "expires_at": now + INVITE_LIFETIME})
            return token, now + INVITE_LIFETIME

    def _invite(self, token: object) -> tuple[str, dict, dict]:
        """(hash, invitation, user) of a link that still works."""
        self._need_invites()
        if isinstance(token, str) and 20 <= len(token) <= 200:
            token_hash = _hash_token(token)
            invite = self.repo.get_invite(token_hash)
            user = self.repo.get_user(invite["username"]) if invite else None
            if (invite and user and user["status"] == "active" and user["role"] == INVITED_ROLE
                    and not invite["revoked"] and invite["used_at"] is None
                    and self._now() < invite["expires_at"]):
                return token_hash, invite, user
        raise AccountError("invite_invalid", 404)   # unknown, used, old: one answer

    def invite_info(self, token: object) -> dict:
        _, invite, user = self._invite(token)
        return {"username": user["username"], "name": user["name"],
                "expires_at": invite["expires_at"].isoformat()}

    def accept_invite(self, token: object, password: object) -> str:
        """Set the invited person's own password.  The link then stops working."""
        with self._admin:
            token_hash, _, user = self._invite(token)
            name = user["username"]
            why = passwords.problem(password, name)
            if why:
                raise AccountError(why)             # the link stays usable
            hashed = passwords.hash_password(password)
            if not self.repo.claim_invite(token_hash, self._now()):
                raise AccountError("invite_invalid", 404)
            self.repo.update_user(name, password_hash=hashed, must_change=False)
            self.repo.delete_user_sessions(name)
            self._unlock(name)
            return name
