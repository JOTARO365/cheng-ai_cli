"""Approvals tied to a hash of exactly what was asked for (SEC-1, docs/APPROVALS.md).

A request names an action from the table and gives its arguments.  The arguments are written in one
fixed form and hashed.  The approval page is built from those arguments by the action's own
template; what a language model wrote about the request is shown apart, labelled as unverified, and
is not what the approver's click is tied to.  An approval can be used once (one atomic step), it
expires, and a one-character difference in the arguments is a different hash and is refused.

Who must approve depends on the risk the *table* gives the action:

    R1  an IT administrator, who may be the one who asked.
    R2  an IT administrator who signed in again within 5 minutes (step-up); may be the one who
        asked; the owner is told every time; at most a few an hour per requester.
    R3  two different people: a person who asked and a second one, or, when what asked was the
        system, a language model or a chat message nobody pressed "send" for, an IT administrator
        and the owner.  Nobody approves their own R3, ever.

The doer (executor) calls ``consume`` with the arguments it was given, and the checks are made again
there: the hash, the risk from the table, the people.  It trusts nothing the control plane says.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Callable

from floormon.approvals import registry
from floormon.approvals.repo import Duplicate

TTL_SEC = 900                    # an approval lives 15 minutes
STEP_UP_SEC = 300                # R2: signed in again within the last 5 minutes
R2_PER_HOUR = 10
STALE_SEC = 600                  # "executing" for longer than this means nobody knows how it ended
ARG_KEY = re.compile(r"^[a-z][a-z_]{0,39}$")
ARG_TEXT_MAX = 500
_BAD_TEXT = re.compile("[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")
APPROVERS = {registry.R1: ("it_admin",), registry.R2: ("it_admin",), registry.R3: ("it_admin", "owner")}
KINDS = ("human", "human-anon", "system")


class ApprovalError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def canonical(action: registry.Action, args: object) -> str:
    """The arguments in one fixed form.  They must be exactly the ones the approval page shows, so
    nothing the approver cannot see is part of what they approve."""
    if not isinstance(args, dict) or set(args) != set(action.shown):
        raise ApprovalError("bad_args")
    clean: dict[str, object] = {}
    for key, value in args.items():
        if not isinstance(key, str) or not ARG_KEY.match(key):
            raise ApprovalError("bad_args")
        if isinstance(value, bool) or isinstance(value, int):
            clean[key] = value
        elif isinstance(value, str) and 0 < len(value) <= ARG_TEXT_MAX and not _BAD_TEXT.search(value):
            clean[key] = value
        else:
            raise ApprovalError("bad_args")
    return json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def hash_of(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def names_the_target(action_type: str, text: str, target_ref: str) -> bool:
    """Whether the thing the requester was checked against is the thing the arguments name:
    the check is made on one and the doer acts on the other."""
    from floormon.authz.core import TARGET_ARG          # it imports this package
    key = TARGET_ARG.get(action_type)
    if not target_ref or key is None:                   # an empty target is for the authorizer to refuse
        return True
    kind, _, ident = target_ref.partition(":")
    return ident == str(json.loads(text).get(key, ""))[:200 - len(kind) - 1]


def enough(row: dict) -> tuple[bool, str]:
    """Whether the people on this approval are enough for its risk.  Pure: the executor runs it
    again on what it reads itself."""
    risk, kind, asker = row["risk"], row["requester_kind"], row["requester_sub"]
    people = row["approvers"]
    if risk == registry.R1:
        return (True, "") if any(a["role"] == "it_admin" for a in people) else (False, "needs_admin")
    if risk == registry.R2:
        ok = any(a["role"] == "it_admin" and a.get("step_up") is True for a in people)
        return (True, "") if ok else (False, "needs_step_up")
    if risk != registry.R3 or any(a["sub"] == asker for a in people):
        return False, "self_approval" if risk == registry.R3 else "bad_risk"
    roles = {a["role"] for a in people if a["role"] in APPROVERS[registry.R3]}
    if kind == "human":
        return (True, "") if people and roles else (False, "needs_second_person")
    if kind in ("system", "human-anon"):
        both = {"it_admin", "owner"} <= roles and len({a["sub"] for a in people}) >= 2
        return (True, "") if both else (False, "needs_owner")
    return False, "bad_kind"


def bootstrap_allowed(by_role: str, active_it_admins: int) -> bool:
    """The one exception to R3: while there is no active IT administrator, the owner may create the
    first one without a second approver.  It closes by itself as soon as there is one; opening it
    again is the owner-recovery procedure (docs/APPROVALS.md), never this function.  The caller
    writes the full audit entry."""
    return by_role == "owner" and active_it_admins == 0


class Approvals:
    def __init__(self, repo: Any, *, clock: Callable[[], datetime],
                 audit: Callable[..., None] = lambda event, **fields: None,
                 tell_owner: Callable[[str], None] = lambda text: None,
                 ttl: int = TTL_SEC, r2_per_hour: int = R2_PER_HOUR,
                 authorize: Callable[[str, str, str, str], None] | None = None,
                 reauthorize: Callable[[dict], None] | None = None) -> None:
        """*authorize(requester, kind, action, target_ref)* runs when a request is made and
        *reauthorize(row)* when the doer is about to act (floormon.authz.approval_hooks).  Both raise
        ApprovalError.  Without them the target is not checked here."""
        self._repo = repo
        self._now = clock
        self._audit = audit
        self._tell_owner = tell_owner
        self._ttl = ttl
        self._r2_per_hour = r2_per_hour
        self._authorize = authorize
        self._reauthorize = reauthorize

    # ── asking ──────────────────────────────────────────────────────────────

    def request(self, *, requester_sub: str, requester_kind: str, requester_role: str,
                action_type: object, args: object, target_ref: str = "") -> dict:
        action = registry.lookup(action_type)
        if action is None:
            self._audit("approval_refused", why="unknown_action", kind=requester_kind)
            raise ApprovalError("unknown_action", 403)               # fails closed
        if requester_kind not in KINDS or not requester_sub:
            raise ApprovalError("bad_request")
        if requester_kind == "human-anon" or (requester_kind == "human" and requester_role not in action.requesters):
            self._audit("approval_refused", why="not_allowed", action=action.action_type, kind=requester_kind)
            raise ApprovalError("not_allowed_requester", 403)
        text = canonical(action, args)
        if self._authorize is not None:
            try:
                self._authorize(requester_sub, requester_kind, action.action_type, target_ref)
            except ApprovalError as err:
                self._audit("approval_refused", why=err.code, action=action.action_type, kind=requester_kind)
                raise
        if not names_the_target(action.action_type, text, str(target_ref)[:200]):
            self._audit("approval_refused", why="target_mismatch", action=action.action_type, kind=requester_kind)
            raise ApprovalError("target_mismatch", 409)
        now = self._now()
        if action.risk == registry.R2 and self._repo.count_since(
                requester_sub, registry.R2, now - timedelta(hours=1)) >= self._r2_per_hour:
            self._audit("approval_refused", why="too_many", action=action.action_type)
            raise ApprovalError("too_many", 429)
        row = {"approval_id": secrets.token_hex(16), "action_type": action.action_type, "args_canonical": text,
               "args_hash": hash_of(text), "requester_sub": requester_sub, "requester_kind": requester_kind,
               "risk": action.risk, "approvers": [], "target_ref": str(target_ref)[:200], "created": now,
               "expires": now + timedelta(seconds=self._ttl), "rejected_by": "", "rejected_ts": None,
               "used_ts": None, "nonce": secrets.token_hex(16)}
        try:
            made = self._repo.insert(row)
        except Duplicate:
            raise ApprovalError("try_again", 409) from None
        self._audit("approval_requested", approval=made["approval_id"], action=action.action_type,
                    risk=action.risk, kind=requester_kind, by=requester_sub)
        return made

    # ── the page the approver sees ──────────────────────────────────────────

    def page(self, approval_id: str, ai_note: str = "") -> dict:
        """Built from the arguments by the action's template.  The note, if any, is shown in its own
        box and is not what the click is bound to."""
        row = self._get(approval_id)
        action = registry.lookup(row["action_type"])
        if action is None:
            raise ApprovalError("unknown_action", 403)
        values = json.loads(row["args_canonical"])
        sentence = action.sentence
        for key, value in values.items():
            sentence = sentence.replace("{" + key + "}", str(value))
        good, why = enough(row)
        return {"approval_id": row["approval_id"], "risk": row["risk"], "action": action.action_type,
                "sentence": sentence, "target_kind": action.target_kind,
                "lines": [{"label": key, "value": str(values[key])} for key in action.shown],
                "args_hash": row["args_hash"], "expires": row["expires"], "asked_by": row["requester_sub"],
                "asked_as": row["requester_kind"], "approvers": [a["sub"] for a in row["approvers"]],
                "needs": [r for r in APPROVERS[row["risk"]]], "missing": "" if good else why,
                "ai_note": {"text": str(ai_note)[:1000], "verified": False, "binding": False}}

    def status(self, approval_id: str) -> str:
        """open | approved | used | rejected | expired.  "approved" means enough people have said yes and it is not used yet."""
        row = self._get(approval_id)
        if row["rejected_ts"] is not None:
            return "rejected"
        if row["used_ts"] is not None:
            return "used"
        if row["expires"] <= self._now():
            return "expired"
        return "approved" if enough(row)[0] else "open"

    def ready(self) -> bool:
        """Whether the tables are there (the migration has been run)."""
        return bool(self._repo.ready())

    def board(self, limit: int = 60) -> list[dict]:
        """The newest requests, each as its page plus where it stands: open, used, rejected or
        expired.  Nothing here does anything; it only reads."""
        now = self._now()
        out = []
        for row in self._repo.recent(max(1, min(int(limit), 200))):
            try:
                card = self.page(row["approval_id"])
            except ApprovalError:
                continue                                            # an action that left the table
            card.pop("ai_note", None)
            if row["rejected_ts"] is not None:
                status = "rejected"
            elif row["used_ts"] is not None:
                status = "used"
            elif row["expires"] <= now:
                status = "expired"
            else:
                status = "open"
            card["status"] = status
            card["seconds_left"] = max(0, int((row["expires"] - now).total_seconds())) if status == "open" else 0
            card["result"] = self.state(row["approval_id"]) if status == "used" else ""
            card["rejected_by"] = row["rejected_by"] if status == "rejected" else ""
            card["approver_roles"] = {a["sub"]: a["role"] for a in row["approvers"]}
            card["target_ref"] = row["target_ref"]
            out.append(card)
        return out

    # ── deciding ────────────────────────────────────────────────────────────

    def _get(self, approval_id: object) -> dict:
        row = self._repo.get(approval_id) if isinstance(approval_id, str) and re.fullmatch("[0-9a-f]{32}", approval_id) else None
        if row is None:
            raise ApprovalError("not_found", 404)
        return row

    def _open(self, row: dict) -> None:
        if row["rejected_ts"] is not None:
            raise ApprovalError("closed", 409)
        if row["used_ts"] is not None:
            raise ApprovalError("already_used", 409)
        if row["expires"] <= self._now():
            raise ApprovalError("expired", 409)

    def approve(self, approval_id: str, *, approver_sub: str, approver_role: str, seen_hash: str,
                step_up_at: datetime | None = None) -> dict:
        """*seen_hash* is the hash of what the approver was shown; it must be what is recorded."""
        row = self._get(approval_id)
        self._open(row)
        if not (isinstance(seen_hash, str) and hmac.compare_digest(seen_hash.encode("utf-8", "replace"),
                                                                      row["args_hash"].encode("ascii"))):
            self._audit("approval_refused", why="hash_mismatch", approval=approval_id, by=approver_sub)
            raise ApprovalError("hash_mismatch", 409)
        if approver_role not in APPROVERS[row["risk"]]:
            self._audit("approval_refused", why="not_an_approver", approval=approval_id, by=approver_sub)
            raise ApprovalError("not_an_approver", 403)
        if approver_sub == row["requester_sub"] and row["risk"] == registry.R3:
            self._audit("approval_refused", why="self_approval", approval=approval_id, by=approver_sub)
            raise ApprovalError("self_approval", 403)
        now = self._now()
        step_up = False
        if row["risk"] == registry.R2:
            if step_up_at is None or not now - timedelta(seconds=STEP_UP_SEC) <= step_up_at <= now:
                self._audit("approval_refused", why="needs_step_up", approval=approval_id, by=approver_sub)
                raise ApprovalError("needs_step_up", 403)
            step_up = True
        entry = {"sub": approver_sub, "role": approver_role, "ts": now.isoformat(), "step_up": step_up}
        if not self._repo.add_approver(approval_id, entry, now):
            raise ApprovalError("closed", 409)                        # used, rejected or expired meanwhile, or already approved by them
        row = self._get(approval_id)
        good, missing = enough(row)
        self._audit("approval_approved", approval=approval_id, by=approver_sub, risk=row["risk"], enough=good)
        if row["risk"] == registry.R2:
            self._tell_owner(f"R2 approved: {row['action_type']} by {approver_sub} (asked by {row['requester_sub']})")
        return {"approval_id": approval_id, "enough": good, "missing": "" if good else missing}

    def reject(self, approval_id: str, *, by: str, role: str) -> None:
        row = self._get(approval_id)
        if role not in APPROVERS[row["risk"]] and by != row["requester_sub"]:
            raise ApprovalError("not_an_approver", 403)
        if not self._repo.reject(approval_id, by, self._now()):
            raise ApprovalError("closed", 409)
        self._audit("approval_rejected", approval=approval_id, by=by)

    # ── the doer ────────────────────────────────────────────────────────────

    def _verify(self, row: dict, args: object) -> registry.Action:
        action = registry.lookup(row["action_type"])
        if action is None or action.risk != row["risk"]:             # the table decides the risk
            raise ApprovalError("risk_mismatch", 403)
        text = canonical(action, args)
        if text != row["args_canonical"] or not hmac.compare_digest(hash_of(text).encode(), row["args_hash"].encode()):
            raise ApprovalError("hash_mismatch", 409)
        if not names_the_target(action.action_type, text, row["target_ref"]):
            raise ApprovalError("target_mismatch", 409)
        good, why = enough(row)
        if not good:
            raise ApprovalError(why or "not_enough_approvers", 403)
        return action

    def consume(self, approval_id: str, args: object) -> dict:
        """The doer, just before it acts: checks everything again, then uses the approval once."""
        row = self._get(approval_id)
        self._open(row)
        self._verify(row, args)
        if self._reauthorize is not None:                            # the person or the target may have changed
            try:
                self._reauthorize(row)
            except ApprovalError as err:
                self._audit("approval_refused", why=err.code, approval=approval_id)
                raise
        claimed = self._repo.claim(approval_id, self._now())
        if claimed is None:                                          # lost a race, or it ran out meanwhile
            self._open(self._get(approval_id))
            raise ApprovalError("already_used", 409)
        self._repo.add_result(approval_id, "executing", self._now())
        self._audit("approval_used", approval=approval_id, action=claimed["action_type"], risk=claimed["risk"])
        return claimed

    def finish(self, approval_id: str, state: str, note: str = "") -> None:
        if state not in ("done", "failed"):
            raise ApprovalError("bad_request")
        self._get(approval_id)
        self._repo.add_result(approval_id, state, self._now(), note)
        self._audit("approval_result", approval=approval_id, state=state)

    def state(self, approval_id: str) -> str:
        """done | failed | executing | unknown | approved (not used yet).  A run that has been
        "executing" for too long is written down as unknown: nobody knows how it ended."""
        row = self._get(approval_id)
        found = self._repo.results(approval_id)
        if not found:
            return "approved" if row["used_ts"] is None else "unknown"
        last = found[-1]
        if last["state"] == "executing" and self._now() - last["ts"] > timedelta(seconds=STALE_SEC):
            self._repo.add_result(approval_id, "unknown", self._now(), "no end was recorded")
            self._audit("approval_result", approval=approval_id, state="unknown")
            return "unknown"
        return last["state"]

    def resume(self, approval_id: str, args: object) -> dict:
        """After a run whose end is unknown: only an action that is the same when done twice may
        be run again by itself.  Anything else waits for a person."""
        row = self._get(approval_id)
        action = self._verify(row, args)
        state = self.state(approval_id)
        if state == "done":
            raise ApprovalError("already_done", 409)
        if state not in ("unknown", "failed"):
            raise ApprovalError("still_running" if state == "executing" else "not_used", 409)
        if not action.idempotent:
            raise ApprovalError("needs_a_person", 409)
        self._repo.add_result(approval_id, "executing", self._now(), "again")
        self._audit("approval_used", approval=approval_id, action=row["action_type"], risk=row["risk"], again=True)
        return row
