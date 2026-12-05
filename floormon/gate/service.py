"""The Access Gate.  It decides nothing about people: it asks the approval service, and the answer comes from a
person on the web page.  An untrusted session never gets a sensitive act done first and approved later.

check()    called before the act.  Allowed at once, or pending_approval with an approval to wait for.
release()  called by the act itself, once, with the same words.  It uses the approval; a second call, another
           person, another resource, another size, another zone or a late call is refused.

What the requester writes (a note, "IT already approved") is never read by this code and changes nothing."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from floormon.approvals import registry
from floormon.approvals.service import ApprovalError, Approvals
from floormon.zones.model import Zone

from .policy import GatePolicy

_NAME = re.compile(r"[^\w .@/\-:฀-๿]")
SIZE_MAX_KB = 10_000_000


@dataclass(frozen=True)
class Decision:
    state: str                  # allowed | pending_approval | refused
    why: str = ""
    approval_id: str = ""
    risk: str = ""
    args: dict | None = None


class Gate:
    def __init__(self, approvals: Approvals, policy: GatePolicy | None = None, *,
                 notify: Callable[[str], None] = lambda text: None,
                 audit: Callable[..., None] = lambda event, **fields: None) -> None:
        self._approvals = approvals
        self._policy = policy or GatePolicy()
        self._notify = notify
        self._audit = audit

    # ── what is asked, in the one form the approval is bound to ─────────────

    def _args(self, who: str, zone: Zone, resource: object, size_kb: object) -> tuple[dict, str]:
        if not isinstance(resource, str) or not resource.strip():
            raise ApprovalError("bad_request")
        name = _NAME.sub("", resource.strip())[:200]
        if not name:
            raise ApprovalError("bad_request")
        size = size_kb if isinstance(size_kb, int) and not isinstance(size_kb, bool) and 0 <= size_kb <= SIZE_MAX_KB else None
        if size is None:
            raise ApprovalError("bad_request")
        label = self._policy.label_of(name)
        return {"account": who, "resource": name, "label": label, "zone": zone.id, "size_kb": size}, label

    @staticmethod
    def _action_type(action: str, label: str) -> str:
        return f"gate.{action}_sensitive" if label == "sensitive" and action != "rag_export" else f"gate.{action}"

    # ── before the act ──────────────────────────────────────────────────────

    def check(self, *, person_sub: str, person_role: str, zone: Zone, action: object, resource: object, size_kb: object = 0) -> Decision:
        if not isinstance(action, str) or not re.fullmatch(r"[a-z_]{1,40}", action):
            return Decision("refused", "unknown_action")
        if action not in self._policy.controlled:
            return Decision("allowed", "not_controlled")
        if zone.trusted:
            return Decision("allowed", "trusted_zone")
        try:
            args, label = self._args(person_sub, zone, resource, size_kb)
            kind = "human" if person_role in registry.GATE_REQUESTERS else "human-anon"
            action_type = self._action_type(action, label)
            if registry.lookup(action_type) is None:                  # a policy named an act the table does not have
                raise ApprovalError("unknown_action", 403)
            made = self._approvals.request(requester_sub=person_sub, requester_kind=kind, requester_role=person_role,
                                           action_type=action_type, args=args, target_ref=f"resource:{args['resource']}"[:200])
        except ApprovalError as err:
            self._audit("access_refused", why=err.code, action=action, zone=zone.id, by=person_sub)
            return Decision("refused", err.code)
        self._audit("access_requested", approval=made["approval_id"], action=action, zone=zone.id, risk=made["risk"], by=person_sub)
        self._notify(f"Access request {made['approval_id'][:8]}: {person_sub} from the untrusted zone {zone.id} wants to {action} "
                     f"{args['resource']} (label {label}, {made['risk']}). Decide on the web page, not in this chat.")
        return Decision("pending_approval", "", made["approval_id"], made["risk"], args)

    # ── the act itself ──────────────────────────────────────────────────────

    def release(self, approval_id: str, *, person_sub: str, zone: Zone, action: str, resource: object, size_kb: object = 0) -> Decision:
        try:
            card = self._approvals.page(approval_id)
            if card["asked_by"] != person_sub:                        # an approval is for the one who asked
                raise ApprovalError("not_yours", 403)
            args, label = self._args(person_sub, zone, resource, size_kb)
            if card["action"] != self._action_type(action, label):
                raise ApprovalError("hash_mismatch", 409)
            self._approvals.consume(approval_id, args)
        except ApprovalError as err:
            self._audit("access_refused", why=err.code, approval=approval_id, by=person_sub)
            return Decision("refused", err.code, approval_id)
        self._audit("access_used", approval=approval_id, action=action, zone=zone.id, by=person_sub)
        return Decision("allowed", "approved", approval_id, args=args)

    def finish(self, approval_id: str, ok: bool, note: str = "") -> None:
        self._approvals.finish(approval_id, "done" if ok else "failed", note)
