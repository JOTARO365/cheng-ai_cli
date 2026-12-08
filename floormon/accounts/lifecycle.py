"""The account lifecycle (T-44): the handlers of the `accounts` executor.  They run only after an approval has been checked by the executor; this file
adds the fences that hold even for an approved request:

 - only accounts of our own domain, only roles and groups the policy lists; never the owner, never an administrator or super administrator (checked
   again at the moment of doing, not only when the request was made)
 - suspend, never delete: there is no handler for `accounts.delete`
 - at most N changes per hour in all; a run of requests stops there until the hour has passed
 - dry-run: the same checks, nothing changed
 - a one-time password goes to `deliver` (a person or a channel the owner chose) and nowhere else: not to the note the executor records, not to the audit
   log, not to an exception; an error here carries its kind, never its content
 - text in a name or a message is data: it is never read as an instruction (nothing here reads free text for commands)."""
from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from floormon.google.directory import DirectoryAdmin, DirectoryError, User

_ACCOUNT = re.compile(r"[a-z][a-z0-9._-]{1,63}")
_DEPT = re.compile(r"[a-z][a-z0-9_]{1,31}")
OFFBOARDING_STEPS = (
    "Collect the laptop, phone, badge and keys", "Move or share the files this person owned (shared drives, mail forwarding for 30 days if the owner agrees)",
    "Remove the person from chats, calendars, printers and shared accounts", "Change passwords of shared accounts the person knew",
    "Check devices assigned to this person in the inventory", "Tell the owner and the department head that it is done")


class LifecycleError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Policy:
    domain: str
    roles: frozenset[str] = frozenset({"dept_member", "it_staff"})              # never owner, never it_admin: those are made by a person, not here
    groups: frozenset[str] = frozenset()                                        # the groups that may be set (full addresses)
    max_changes_per_hour: int = 10
    dry_run: bool = False


class Lifecycle:
    def __init__(self, directory: DirectoryAdmin, policy: Policy, *, deliver: Callable[[str, str], None],
                 checklist: Callable[[str, list[str]], None] = lambda email, steps: None,
                 audit: Callable[..., None] = lambda event, **f: None, clock: Callable[[], float] = time.monotonic) -> None:
        self._dir, self._p, self._deliver, self._checklist, self._audit, self._clock = directory, policy, deliver, checklist, audit, clock
        self._done: deque[float] = deque()

    # ── fences ──────────────────────────────────────────────────────────────

    def _email(self, account: object) -> str:
        if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
            raise LifecycleError("bad_account")
        return f"{account}@{self._p.domain}"

    def _target(self, account: object) -> tuple[str, User]:
        email = self._email(account)
        user = self._dir.get_user(email)
        if user is None:
            raise LifecycleError("no_such_user")
        if user.is_super_admin:
            raise LifecycleError("super_admin_protected")
        if user.is_admin:
            raise LifecycleError("admin_protected")
        return email, user

    def _rate(self) -> None:
        now = self._clock()
        while self._done and now - self._done[0] > 3600:
            self._done.popleft()
        if len(self._done) >= self._p.max_changes_per_hour:
            raise LifecycleError("rate_limited")

    def _go(self, would: str, change: Callable[[], str]) -> str:
        """Dry-run says what it would do; a real run counts against the hourly limit before it changes anything."""
        if self._p.dry_run:
            return "dry-run: would " + would
        self._rate()
        self._done.append(self._clock())
        return change()

    @staticmethod
    def _guard_dir(fn: Callable[[], str]) -> str:
        try:
            return fn()
        except DirectoryError as err:
            raise LifecycleError(err.code) from None

    # ── the handlers ────────────────────────────────────────────────────────

    def create(self, args: dict) -> str:
        email = self._email(args.get("account"))
        role, dept = args.get("role"), args.get("dept")
        if role not in self._p.roles or not isinstance(dept, str) or not _DEPT.fullmatch(dept):
            raise LifecycleError("role_or_dept_not_allowed")

        def do() -> str:
            password = self._dir.create_user(email, str(args["account"]))
            self._hand_over(email, password)
            return f"created {args['account']} ({role}, {dept}); a one-time password was handed over"
        return self._go(f"create {args.get('account')}", lambda: self._guard_dir(do))

    def suspend(self, args: dict) -> str:
        email, _ = self._target(args.get("account"))
        return self._go(f"suspend {args['account']}", lambda: self._guard_dir(lambda: (self._dir.suspend_user(email), f"suspended {args['account']}")[1]))

    def unlock(self, args: dict) -> str:
        email, _ = self._target(args.get("account"))
        return self._go(f"unlock {args['account']}", lambda: self._guard_dir(lambda: (self._dir.unlock_user(email), f"unlocked {args['account']}")[1]))

    def reset_password(self, args: dict) -> str:
        email, _ = self._target(args.get("account"))

        def do() -> str:
            self._hand_over(email, self._dir.reset_password(email))
            return f"reset the password of {args['account']}; a one-time password was handed over"
        return self._go(f"reset the password of {args['account']}", lambda: self._guard_dir(do))

    def set_groups(self, args: dict) -> str:
        email, _ = self._target(args.get("account"))
        raw = args.get("groups")
        groups = sorted({g.strip() for g in raw.split(",") if g.strip()}) if isinstance(raw, str) else None
        if groups is None or len(groups) > 20 or not set(groups) <= self._p.groups:
            raise LifecycleError("group_not_allowed")
        return self._go(f"set the groups of {args['account']}", lambda: self._guard_dir(lambda: (self._dir.set_groups(email, groups), f"set {len(groups)} group(s) of {args['account']}")[1]))

    def offboard(self, args: dict) -> str:
        email, _ = self._target(args.get("account"))

        def do() -> str:
            self._dir.suspend_user(email)
            self._dir.set_groups(email, [])
            self._checklist(email, list(OFFBOARDING_STEPS))
            return f"suspended {args['account']}, removed from all groups, checklist of {len(OFFBOARDING_STEPS)} steps made as a work order"
        return self._go(f"offboard {args['account']}", lambda: self._guard_dir(do))

    def _hand_over(self, email: str, password: str) -> None:
        try:
            self._deliver(email, password)
        except Exception:  # noqa: BLE001 - the password is lost with this failure: say so, say nothing of it
            self._audit("account_password_not_delivered", account=email.split("@")[0])
            raise LifecycleError("delivery_failed") from None

    def handlers(self) -> dict[str, Callable[[dict], str]]:
        """What the `accounts` executor may do.  `accounts.delete` is not here, on purpose."""
        def audited(name: str, fn: Callable[[dict], str]) -> Callable[[dict], str]:
            def run(args: dict) -> str:
                try:
                    note = fn(args)
                except LifecycleError as err:
                    self._audit("account_action_refused", action=name, why=err.code)
                    raise
                self._audit("account_action", action=name, account=str(args.get("account", ""))[:64], dry_run=self._p.dry_run)
                return note
            return run
        return {"accounts.create": audited("create", self.create), "accounts.suspend": audited("suspend", self.suspend), "accounts.unlock": audited("unlock", self.unlock),
                "accounts.reset_password": audited("reset", self.reset_password), "accounts.set_groups": audited("set_groups", self.set_groups),
                "offboarding.run": audited("offboard", self.offboard)}
