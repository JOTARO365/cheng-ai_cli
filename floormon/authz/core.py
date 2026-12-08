"""The table of who may act on whose, and the checks that read it.

    scope "self"  the target is the requester's own
    scope "dept"  the target belongs to the requester's own department
    scope "any"   any target the system knows

A rule names, for each role that may ask at all, how far that role reaches.  A role that is not named
may not.  Nothing is guessed: a target is an id the system knows (``kind:id``); free text is turned
into one by ``resolve``, which refuses when it finds none or more than one.  ``recheck`` runs when the
doer is about to act and reads the person and the target again, because either may have changed while
the approval waited.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from floormon.approvals import registry

SCOPES = ("self", "dept", "any")
REF = re.compile(r"^([a-z]{3,12}):([A-Za-z0-9_.@-]{1,80})$")
FIND_MAX = 5


class AuthzError(Exception):
    def __init__(self, code: str, status: int = 403) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Person:
    sub: str
    role: str
    dept: str
    active: bool = True


@dataclass(frozen=True)
class Target:
    kind: str
    id: str
    dept: str = ""             # "" = it belongs to no department
    owner: str = ""            # who it is or who it belongs to ("" = nobody)
    role: str = ""             # for an account: its role
    active: bool = True

    @property
    def ref(self) -> str:
        return f"{self.kind}:{self.id}"


class Directory(Protocol):
    def person(self, sub: str) -> Person | None: ...
    def get(self, kind: str, ident: str) -> Target | None: ...
    def find(self, kind: str, text: str) -> list[Target]: ...


@dataclass(frozen=True)
class Rule:
    kind: str                                   # the kind of target this action is done to
    reach: dict[str, str]                       # role -> scope
    protected: frozenset[str] = frozenset()     # roles of an account that this action may never be done to


IT = ("it_staff", "it_admin")
_ACCOUNT_GUARD = frozenset({"owner"})           # only the owner touches the owner's account, never through here
RULES: dict[str, Rule] = {
    "probe.read_status": Rule("device", {r: "any" for r in IT}),
    "ticket.reassign": Rule("ticket", {"it_staff": "any", "it_admin": "any", "dept_member": "self"}),
    "accounts.unlock": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "accounts.reset_password": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "workspace.restart_service": Rule("service", {r: "any" for r in IT}),
    "accounts.create": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "accounts.suspend": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "accounts.set_groups": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "accounts.delete": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD),
    "accounts.change_role": Rule("account", {r: "any" for r in IT}, _ACCOUNT_GUARD | {"it_admin"}),
    "policy.change": Rule("policy", {"it_admin": "any"}),
    "workspace.share_outside": Rule("file", {"it_staff": "dept", "it_admin": "any"}),
    "offboarding.run": Rule("account", {"it_admin": "any"}, _ACCOUNT_GUARD),
    "departments.add": Rule("department", {"it_admin": "any"}),
    "workflow.activate": Rule("department", {"it_admin": "any"}),
    "workflow.rollback": Rule("department", {"it_admin": "any"}),
    **{a.action_type: Rule("resource", {r: "any" for r in a.requesters}) for a in registry.GATE_ACTIONS},
}


# Which of an action's arguments names its target.  The request form turns what was typed there into
# one known id, and the id replaces the typed text, so that what the approver reads is what is acted on.
TARGET_ARG: dict[str, str] = {
    "probe.read_status": "device", "ticket.reassign": "ticket", "accounts.unlock": "account",
    "accounts.reset_password": "account", "workspace.restart_service": "service", "accounts.create": "account",
    "accounts.suspend": "account", "accounts.set_groups": "account", "accounts.delete": "account", "accounts.change_role": "account",
    "policy.change": "policy", "workspace.share_outside": "file", "offboarding.run": "account", "departments.add": "department",
    "workflow.activate": "department", "workflow.rollback": "department",
    **{a.action_type: "resource" for a in registry.GATE_ACTIONS},
}
NEW_ACCOUNT = re.compile(r"^[a-z][a-z0-9._-]{1,63}$")
NEW_DEPT = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


def rule_gaps() -> list[str]:
    """Actions in the approval table that have no rule here.  Must be empty."""
    return sorted(set(registry.ACTIONS) - set(RULES))


class Authz:
    def __init__(self, directory: Directory) -> None:
        self._dir = directory

    # ── turning words into one known thing ──────────────────────────────────

    def resolve(self, action_type: str, text: object) -> str:
        """The ``kind:id`` of the one thing *text* names, or a refusal.  Never a guess."""
        rule = RULES.get(action_type) if isinstance(action_type, str) else None
        if rule is None:
            raise AuthzError("no_rule")
        if not isinstance(text, str) or not text.strip() or len(text) > 200:
            raise AuthzError("bad_target")
        if action_type == "accounts.create":                       # a name that is not taken yet
            name = text.strip().lower()
            if not NEW_ACCOUNT.match(name):
                raise AuthzError("bad_target")
            if self._dir.get("account", name) is not None:
                raise AuthzError("already_exists", 409)
            return "account:" + name
        found = self._dir.find(rule.kind, text.strip())[:FIND_MAX]
        if not found:
            raise AuthzError("unknown_target", 404)
        if len(found) > 1:
            raise AuthzError("ambiguous_target", 409)
        return found[0].ref

    # ── the decision ────────────────────────────────────────────────────────

    def _target(self, action_type: object, ref: object) -> tuple[Rule, Target]:
        """The target is one the system knows, of the kind this action is done to, and not one
        this action may never be done to.  Nothing about who asks."""
        rule = RULES.get(action_type) if isinstance(action_type, str) else None
        if rule is None:
            raise AuthzError("no_rule")                                    # default deny
        match = REF.match(ref) if isinstance(ref, str) else None
        if match is None or match.group(1) != rule.kind:
            raise AuthzError("bad_target")
        if action_type == "departments.add":                       # the department does not exist yet
            if not NEW_DEPT.match(match.group(2)):
                raise AuthzError("bad_target")
            if self._dir.get("department", match.group(2)) is not None:
                raise AuthzError("already_exists", 409)
            return rule, Target("department", match.group(2))
        if action_type == "accounts.create":                       # the account does not exist yet
            if not NEW_ACCOUNT.match(match.group(2)):
                raise AuthzError("bad_target")
            if self._dir.get("account", match.group(2)) is not None:
                raise AuthzError("already_exists", 409)
            return rule, Target("account", match.group(2))
        target = self._dir.get(match.group(1), match.group(2))
        if target is None:
            raise AuthzError("unknown_target", 404)
        if not target.active and rule.kind == "account" and not action_type.endswith(("create", "suspend", "delete")):
            raise AuthzError("target_not_active")
        if rule.kind == "account" and target.role in rule.protected:
            raise AuthzError("protected_target")
        return rule, target

    def known_target(self, action_type: object, ref: object) -> Target:
        """For what the system itself asks (no person to check): only the target is checked."""
        return self._target(action_type, ref)[1]

    def _decide(self, sub: str, action_type: object, ref: object) -> Target:
        rule, target = self._target(action_type, ref)
        who = self._dir.person(sub)
        if who is None or not who.active:
            raise AuthzError("requester_unknown")
        scope = rule.reach.get(who.role)
        if scope not in SCOPES:
            raise AuthzError("role_not_allowed")
        if scope == "self" and not (target.owner and target.owner == who.sub):
            raise AuthzError("not_yours")
        if scope == "dept" and not (target.dept and target.dept == who.dept):
            raise AuthzError("other_department")
        return target

    def check(self, requester_sub: str, action_type: object, ref: object) -> Target:
        """When the request is made."""
        return self._decide(requester_sub, action_type, ref)

    def recheck(self, requester_sub: str, action_type: object, ref: object) -> Target:
        """When the doer is about to act: the same question, asked of what is true now."""
        return self._decide(requester_sub, action_type, ref)


class AccountsDirectory:
    """People and accounts from the account service; tickets from the work store."""

    def __init__(self, accounts: Any, work: Any = None, resources: Any = None, departments: Any = None) -> None:
        """*resources(ident)* gives the Target of a file, folder or query the Access Gate knows, or None."""
        self._accounts = accounts
        self._work = work
        self._resources = resources
        self._departments = departments                       # departments(ident) -> True when the department exists

    def person(self, sub: str) -> Person | None:
        user = self._accounts.repo.get_user(sub) if isinstance(sub, str) else None
        if user is None:
            return None
        return Person(user["username"], user["role"], user.get("dept") or "", user["status"] == "active")

    def _account(self, user: dict) -> Target:
        return Target("account", user["username"], user.get("dept") or "", user["username"], user["role"],
                      user["status"] == "active")

    def get(self, kind: str, ident: str) -> Target | None:
        if kind == "account":
            user = self._accounts.repo.get_user(ident)
            return self._account(user) if user else None
        if kind == "department":
            found = self._departments(ident) if self._departments is not None else None
            return Target("department", ident) if found else None
        if kind == "resource":
            return self._resources(ident) if self._resources is not None else None
        if kind == "ticket" and self._work is not None and ident.isdigit():
            ticket = self._work.repo.get_ticket(int(ident))
            if ticket is None:
                return None
            maker = self._accounts.repo.get_user(ticket["created_by"]) or {}
            return Target("ticket", ident, maker.get("dept") or "", ticket["created_by"])
        return None

    def find(self, kind: str, text: str) -> list[Target]:
        if kind == "account":
            lowered = text.lower()
            return [self._account(u) for u in self._accounts.repo.list_users()
                    if u["username"].lower() == lowered or u["name"].lower() == lowered]
        if kind == "ticket":
            number = text.upper().removeprefix("TKT-").lstrip("0")
            target = self.get("ticket", number) if number.isdigit() else None
            return [target] if target else []
        return []


def approval_hooks(authz: Authz):
    """(before, again) for ``Approvals``: the first when a request is made, the second when the doer
    is about to act.  A person is checked against their reach; the system's own requests only
    against the target."""
    from floormon.approvals.service import ApprovalError

    def run(call, *args):
        try:
            call(*args)
        except AuthzError as err:
            raise ApprovalError("target_" + err.code, err.status) from None

    def before(requester_sub: str, requester_kind: str, action_type: str, target_ref: str) -> None:
        if requester_kind == "human":
            run(authz.check, requester_sub, action_type, target_ref)
        else:
            run(authz.known_target, action_type, target_ref)

    def again(row: dict) -> None:
        if row["requester_kind"] == "human":
            run(authz.recheck, row["requester_sub"], row["action_type"], row["target_ref"])
        else:
            run(authz.known_target, row["action_type"], row["target_ref"])

    return before, again
