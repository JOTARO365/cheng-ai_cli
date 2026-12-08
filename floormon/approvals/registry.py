"""The table of actions that may need an approval, and how risky each one is.

The risk level comes from here, written in code, and never from a language model or from the
request.  An action that is not in the table is refused (it fails closed).  A level is the higher
of what a runbook level (L0/L1/L2) and a card tier (A to D) would give (docs/APPROVALS.md).

Nothing here does anything to a system.  The doers (executors) are a later task; this is only
the contract they will check against.
"""
from __future__ import annotations

from dataclasses import dataclass

R1, R2, R3 = "R1", "R2", "R3"
RISKS = (R1, R2, R3)
# The doers.  Each has its own Windows account and its own key, so that one that is broken into
# does not hold what another one holds.  "probe" only ever reads.  "notify" has no action yet.
EXECUTORS = ("accounts", "workspace", "notify", "probe")

# Who may ask for an action of this kind.  The owner does no daily IT work, so the owner is in
# none of these lists; the owner only approves R3.
IT_ROLES = ("it_staff", "it_admin")


GATE_REQUESTERS = ("dept_member", "it_staff", "it_admin")
GATE_SHOWN = ("account", "resource", "label", "zone", "size_kb")
GATE_KINDS = {"file_upload": "upload {resource}", "file_download": "download {resource}", "bulk_query": "run the bulk query {resource}",
              "rag_export": "export {resource} from the knowledge base"}


@dataclass(frozen=True)
class Action:
    action_type: str
    risk: str
    idempotent: bool
    target_kind: str              # what the target is, as the page tells the approver
    shown: tuple[str, ...]        # the arguments the approval page shows, in this order
    sentence: str                 # the page's own wording; {name} is filled from the arguments
    requesters: tuple[str, ...] = IT_ROLES
    executor: str = "accounts"    # which doer (own account and key) carries it out: EXECUTORS


# Level by ticket-side runbook level or card tier: L0/A -> R1, L1/B -> R2, L2/C/D and anything done
# to accounts, policy or data leaving the company -> R3.
def _gate_actions() -> tuple["Action", ...]:
    """Access Gate (AF 5.15): a sensitive act from an untrusted zone waits for a person on the web page.
    data labelled sensitive, and any export from the knowledge base, is R3; the rest is R2."""
    rows = []
    for kind, what in GATE_KINDS.items():
        text = "Let {account}, from the untrusted zone {zone}, " + what + " (data label {label}, about {size_kb} KB)"
        rows.append(Action(f"gate.{kind}", R3 if kind == "rag_export" else R2, False, "resource", GATE_SHOWN, text, GATE_REQUESTERS, "workspace"))
        if kind != "rag_export":
            rows.append(Action(f"gate.{kind}_sensitive", R3, False, "resource", GATE_SHOWN, text, GATE_REQUESTERS, "workspace"))
    return tuple(rows)


GATE_ACTIONS = _gate_actions()
ACTIONS: dict[str, Action] = {a.action_type: a for a in (
    Action("probe.read_status", R1, True, "device", ("device",), "Read the status of {device}", executor="probe"),
    Action("ticket.reassign", R1, True, "ticket", ("ticket", "to"), "Give ticket {ticket} to {to}",
           IT_ROLES + ("dept_member",), "workspace"),
    Action("accounts.unlock", R2, True, "account", ("account",), "Unlock the account {account}"),
    Action("accounts.reset_password", R2, False, "account", ("account",),
           "Reset the password of {account} (they must change it at the next sign-in)"),
    Action("workspace.restart_service", R2, True, "service", ("service", "host"),
           "Restart the service {service} on {host}", executor="workspace"),
    Action("accounts.create", R3, False, "account", ("account", "role", "dept"),
           "Create the account {account} with the role {role} in {dept}"),
    Action("accounts.suspend", R3, True, "account", ("account",), "Suspend the account {account}"),
    Action("accounts.set_groups", R3, True, "account", ("account", "groups"), "Set the groups of {account} to: {groups}"),
    Action("accounts.delete", R3, False, "account", ("account",), "Delete the account {account}"),
    Action("accounts.change_role", R3, True, "account", ("account", "role"),
           "Change the role of {account} to {role}"),
    Action("policy.change", R3, True, "policy", ("policy", "change"), "Change the policy {policy}: {change}"),
    Action("workspace.share_outside", R3, False, "file", ("file", "with"),
           "Share {file} with {with} outside the company", executor="workspace"),
    Action("offboarding.run", R3, False, "account", ("account",), "Offboard {account}"),
    Action("departments.add", R3, False, "department", ("department", "kind", "name", "data_class", "isolation"),
           "Add the department {department} ({name}), from the {kind} template, data class {data_class}, isolation level {isolation}", ("it_admin",), "workspace"),
    Action("workflow.activate", R3, False, "department", ("department", "version", "digest"),
           "Make version {version} (digest {digest}) the workflow of the department {department}", ("it_admin",), "workspace"),
    Action("workflow.rollback", R3, False, "department", ("department", "version", "digest"),
           "Put the workflow of the department {department} back to version {version} (digest {digest})", ("it_admin",), "workspace"),
    *GATE_ACTIONS,
)}

# Things the system does by itself and that never need a person each time: reading, opening a
# ticket or a note.  They are not "actions" in the sense of this table (docs/APPROVALS.md).
AUTOMATIC = frozenset({"ticket.open", "incident.note", "runbook.l0", "runbook.l1"})


def lookup(action_type: object) -> Action | None:
    return ACTIONS.get(action_type) if isinstance(action_type, str) else None


def coverage_gaps(known: set[str]) -> list[str]:
    """Actions somebody listed as existing that have no rule here.  The tests keep this empty."""
    return sorted(a for a in known if a not in ACTIONS and a not in AUTOMATIC)
