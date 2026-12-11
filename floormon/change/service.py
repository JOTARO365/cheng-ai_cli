"""Changes from request to close.

    draft -> submitted -> approved -> implementing -> verified -> closed
                                                   \\-> failed -> rolled_back -> closed
    any open state -> cancelled (the requester or an administrator); submitted/approved -> rejected or expired

The approvers are the ones of the approval levels (floormon/approvals): the same roles, the same step-up for
R2, the same rule that R3 needs a second person.  Changes add three things: nobody approves their own
change at any level, an R3 change needs the owner, and an approval belongs to one exact plan (a hash of
it): an edit after approval puts the change back to draft.  What is approved here is the change; every
action carried out during it still goes through its own approval.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.approvals.service import APPROVERS, STEP_UP_SEC, enough
from floormon.change import rules
from floormon.change.repo import Conflict
from floormon.change.rules import ChangeError

REQUESTERS = ("it_staff", "it_admin")
EDITABLE = ("draft", "submitted", "approved")
CANCELLABLE = ("draft", "submitted", "approved")
ACTIVE = ("approved", "implementing")                 # these hold their place in the calendar
EARLY_START = timedelta(minutes=30)
OVERRUN = timedelta(hours=4)
FINAL = ("closed", "cancelled", "rejected", "expired")


class Changes:
    def __init__(self, repo: Any, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 audit: Callable[..., None] = lambda event, **fields: None,
                 tell_owner: Callable[[str], None] = lambda message: None,
                 windows: tuple = rules.DEFAULT_WINDOWS,
                 admins: Callable[[], set[str]] | None = None) -> None:
        self._repo = repo
        self._now = clock
        self._audit = audit
        self._tell_owner = tell_owner
        self._windows = windows
        self._admins = admins                       # the active IT administrators; None: cannot tell

    def ready(self) -> bool:
        return bool(self._repo.ready())

    # ── helpers ────────────────────────────────────────────────────────────
    def _get(self, change_id: object) -> dict:
        doc = self._repo.get(change_id) if isinstance(change_id, str) and len(change_id) == 16 else None
        if doc is None:
            raise ChangeError("not_found", 404)
        return doc

    def _save(self, doc: dict, event: str, by: str, note: str = "") -> dict:
        expected = doc["rev"]
        doc["rev"] = expected + 1
        doc["updated"] = self._now().isoformat()
        doc["events"].append({"ts": doc["updated"], "by": by, "event": event, "note": note[:300]})
        try:
            self._repo.update(doc, expected)
        except Conflict:
            raise ChangeError("changed_meanwhile", 409) from None
        self._audit(f"change_{event}", change=doc["change_id"], by=by, state=doc["state"], risk=doc["risk"])
        return doc

    def _assess(self, doc: dict) -> None:
        verdict = rules.assess(doc["data"], self._windows)
        doc.update(risk=verdict["risk"], reasons=verdict["reasons"], outside_window=verdict["outside_window"],
                   missing=verdict["missing"], plan_hash=rules.plan_hash(doc["data"]))

    @staticmethod
    def _word(a: str) -> str:
        return a.lower().strip()

    def _conflicts(self, doc: dict) -> list[str]:
        """Other changes in the calendar that touch the same thing at an overlapping time."""
        mine = {self._word(a) for a in doc["data"]["affected"]}
        start, end = rules.when(doc["data"]["planned_start"], "s"), rules.when(doc["data"]["planned_end"], "e")
        clashes = []
        for other in self._repo.all():
            if other["change_id"] == doc["change_id"] or other["state"] not in ACTIVE:
                continue
            o_start, o_end = rules.when(other["data"]["planned_start"], "s"), rules.when(other["data"]["planned_end"], "e")
            if o_start < end and start < o_end and mine & {self._word(a) for a in other["data"]["affected"]}:
                clashes.append(other["change_id"])
        return clashes

    def _may_touch(self, doc: dict, by: str, role: str) -> None:
        if by != doc["requester_sub"] and role != "it_admin":
            raise ChangeError("not_allowed", 403)

    @staticmethod
    def _authors(doc: dict) -> set[str]:
        """Who asked, and everyone who has rewritten the plan since."""
        return {doc["requester_sub"], *(e["by"] for e in doc["events"] if e["event"] == "edited")}

    def may_approve_own_edit(self, doc: dict, by: str, role: str) -> bool:
        """Someone who rewrote another person's plan may still approve it when there is no other
        IT administrator to do so.  Never their own request, and never R3, which the owner can take."""
        if role != "it_admin" or doc["risk"] == rules.R3 or by == doc["requester_sub"] or by not in self._authors(doc):
            return False
        if self._admins is None:
            return False
        found = self._admins()
        return by in found and not found - {by}

    # ── asking ─────────────────────────────────────────────────────────────
    def create(self, *, by: str, role: str, fields: object) -> dict:
        if role not in REQUESTERS or not by:
            raise ChangeError("not_allowed_requester", 403)
        if not isinstance(fields, dict):
            raise ChangeError("bad_fields")
        now = self._now().isoformat()
        doc = {"change_id": secrets.token_hex(8), "rev": 1, "state": "draft", "requester_sub": by, "data": rules.clean(fields),
               "approvals": [], "events": [], "created": now, "updated": now, "outcome": "", "review": None}
        self._assess(doc)
        doc["events"].append({"ts": now, "by": by, "event": "created", "note": ""})
        self._repo.insert(doc)
        self._audit("change_created", change=doc["change_id"], by=by, risk=doc["risk"])
        return doc

    def edit(self, change_id: str, *, by: str, role: str, fields: object) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] not in EDITABLE or not isinstance(fields, dict):
            raise ChangeError("not_editable", 409)
        was = doc["state"]
        doc["data"] = rules.clean({**doc["data"], **fields})
        self._assess(doc)
        cleared = was in ("submitted", "approved")
        doc["approvals"] = []
        doc["state"] = "draft"
        return self._save(doc, "edited", by, "approvals cleared" if cleared else "")

    def submit(self, change_id: str, *, by: str, role: str) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] != "draft":
            raise ChangeError("not_draft", 409)
        self._assess(doc)
        if doc["missing"]:
            raise ChangeError("plan_incomplete:" + ",".join(doc["missing"]), 422)
        if rules.when(doc["data"]["planned_end"], "e") <= self._now():
            raise ChangeError("window_in_the_past", 422)
        if self._conflicts(doc):
            raise ChangeError("conflicts_with_another_change", 409)
        doc["state"] = "submitted"
        return self._save(doc, "submitted", by)

    # ── deciding ───────────────────────────────────────────────────────────
    def approve(self, change_id: str, *, by: str, role: str, seen_hash: str, step_up_at: datetime | None = None) -> dict:
        doc = self._get(change_id)
        if doc["state"] != "submitted":
            raise ChangeError("not_submitted", 409)
        if seen_hash != doc["plan_hash"]:
            raise ChangeError("plan_changed", 409)                   # the approver saw an older plan
        if role not in APPROVERS[doc["risk"]]:
            raise ChangeError("not_an_approver", 403)
        own_edit = by in self._authors(doc)
        if own_edit and not self.may_approve_own_edit(doc, by, role):
            raise ChangeError("self_approval", 403)
        if any(a["sub"] == by for a in doc["approvals"]):
            raise ChangeError("already_approved", 409)
        now = self._now()
        step_up = False
        if doc["risk"] == rules.R2 or own_edit:                      # nobody else looks: the password again
            if step_up_at is None or not now - timedelta(seconds=STEP_UP_SEC) <= step_up_at <= now:
                raise ChangeError("needs_step_up", 403)
            step_up = True
        if self._conflicts(doc):
            raise ChangeError("conflicts_with_another_change", 409)
        doc["approvals"].append({"sub": by, "role": role, "ts": now.isoformat(), "step_up": step_up, "plan_hash": doc["plan_hash"], "own_edit": own_edit})
        good, missing = self._enough(doc)
        if good:
            doc["state"] = "approved"
        self._save(doc, "approved" if good else "approval_added", by,
                   "approved a plan they had edited: no other IT administrator" if own_edit else "" if good else missing)
        return doc

    def _enough(self, doc: dict) -> tuple[bool, str]:
        good, missing = enough({"risk": doc["risk"], "requester_kind": "human", "requester_sub": doc["requester_sub"],
                                "approvers": doc["approvals"]})
        if good and doc["risk"] == rules.R3 and not any(a["role"] == "owner" for a in doc["approvals"]):
            return False, "needs_owner"
        return good, missing

    def reject(self, change_id: str, *, by: str, role: str, reason: str = "") -> dict:
        doc = self._get(change_id)
        if doc["state"] not in ("submitted", "approved"):
            raise ChangeError("not_open", 409)
        if role not in APPROVERS[doc["risk"]]:
            raise ChangeError("not_an_approver", 403)
        doc["state"] = "rejected"
        return self._save(doc, "rejected", by, rules.text(reason, "reason", required=False, limit=300))

    def cancel(self, change_id: str, *, by: str, role: str) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] not in CANCELLABLE:
            raise ChangeError("cannot_cancel", 409)
        doc["state"] = "cancelled"
        return self._save(doc, "cancelled", by)

    # ── doing ──────────────────────────────────────────────────────────────
    def start(self, change_id: str, *, by: str, role: str) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] != "approved":
            raise ChangeError("not_approved", 409)
        now = self._now()
        if doc["plan_hash"] != rules.plan_hash(doc["data"]) or any(a["plan_hash"] != doc["plan_hash"] for a in doc["approvals"]):
            raise ChangeError("plan_changed", 409)
        if not self._enough(doc)[0]:
            raise ChangeError("approval_not_enough", 403)
        start, end = rules.when(doc["data"]["planned_start"], "s"), rules.when(doc["data"]["planned_end"], "e")
        approved_at = max(datetime.fromisoformat(a["ts"]) for a in doc["approvals"])
        if now < start - EARLY_START:
            raise ChangeError("too_early", 409)
        if now > end or now - approved_at > timedelta(days=rules.APPROVAL_DAYS):
            raise ChangeError("approval_expired", 409)
        if doc["data"]["category"] == "normal" and not doc["outside_window"] and not rules.in_window(start, end, self._windows):
            raise ChangeError("outside_window", 409)
        if self._conflicts(doc):
            raise ChangeError("conflicts_with_another_change", 409)
        doc["state"] = "implementing"
        doc["started"] = now.isoformat()
        return self._save(doc, "started", by)

    def complete(self, change_id: str, *, by: str, role: str, results: object, note: str = "") -> dict:
        """Report the checks made after the change.  Every planned step needs an answer; any 'no' means failed."""
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] != "implementing":
            raise ChangeError("not_implementing", 409)
        steps = doc["data"]["verify_steps"]
        if not isinstance(results, list) or len(results) != len(steps) or not all(
                isinstance(r, dict) and isinstance(r.get("ok"), bool) for r in results):
            raise ChangeError("results_must_match_steps", 422)
        doc["checks"] = [{"step": step, "ok": r["ok"]} for step, r in zip(steps, results)]
        good = all(r["ok"] for r in results)
        doc["state"], doc["outcome"], doc["finished"] = ("verified" if good else "failed"), ("ok" if good else "failed"), self._now().isoformat()
        if not good:
            self._tell_owner(f"Change {doc['change_id']} failed its checks: {doc['data']['title'][:80]}")
        return self._save(doc, "verified" if good else "failed", by, rules.text(note, "note", required=False, limit=300))

    def rolled_back(self, change_id: str, *, by: str, role: str, note: str) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] not in ("failed", "implementing"):
            raise ChangeError("nothing_to_roll_back", 409)
        doc["state"], doc["outcome"] = "rolled_back", "rolled_back"
        doc.setdefault("finished", self._now().isoformat())
        return self._save(doc, "rolled_back", by, rules.text(note, "note", limit=300))

    def review(self, change_id: str, *, by: str, role: str, note: str) -> dict:
        doc = self._get(change_id)
        if role not in ("it_admin", "owner") or by in self._authors(doc):
            raise ChangeError("not_a_reviewer", 403)
        if doc["state"] not in ("verified", "failed", "rolled_back"):
            raise ChangeError("not_finished", 409)
        doc["review"] = {"by": by, "ts": self._now().isoformat(), "note": rules.text(note, "note", limit=500)}
        return self._save(doc, "reviewed", by)

    def close(self, change_id: str, *, by: str, role: str) -> dict:
        doc = self._get(change_id)
        self._may_touch(doc, by, role)
        if doc["state"] not in ("verified", "rolled_back"):
            raise ChangeError("not_finished", 409)                   # a failed change is closed only after its rollback
        if (doc["data"]["category"] == "emergency" or doc["outcome"] == "rolled_back") and not doc["review"]:
            raise ChangeError("review_needed", 409)
        doc["state"] = "closed"
        return self._save(doc, "closed", by)

    def covering(self, labels: list[str], moment: datetime, slack: timedelta = timedelta(hours=1)) -> list[str]:
        """Change requests that name one of *labels* in what they affect and whose window (or actual run) includes *moment*,
        give or take *slack*.  A change that was only asked for, rejected or cancelled covers nothing."""
        wanted = {self._word(x) for x in labels if x}
        found = []
        for doc in self._repo.all():
            if doc["state"] not in ("approved", "implementing", "verified", "failed", "rolled_back", "closed"):
                continue
            if not wanted & {self._word(a) for a in doc["data"]["affected"]}:
                continue
            start = rules.when(doc["data"]["planned_start"], "s")
            end = rules.when(doc["data"]["planned_end"], "e")
            if doc.get("started"):
                start = min(start, datetime.fromisoformat(doc["started"]))
            if doc.get("finished"):
                end = max(end, datetime.fromisoformat(doc["finished"]))
            if start - slack <= moment <= end + slack:
                found.append(doc["change_id"])
        return found

    # ── looking ────────────────────────────────────────────────────────────
    def get(self, change_id: str) -> dict:
        return self._get(change_id)

    def board(self, state: str | None = None, limit: int = 100) -> list[dict]:
        rows = sorted(self._repo.all(), key=lambda d: d["data"]["planned_start"])
        if state:
            rows = [d for d in rows if d["state"] == state]
        return [{k: d[k] for k in ("change_id", "state", "risk", "requester_sub", "updated")} | {
            "title": d["data"]["title"], "planned_start": d["data"]["planned_start"], "planned_end": d["data"]["planned_end"],
            "category": d["data"]["category"]} for d in rows[-limit:]]

    def sweep(self) -> dict:
        """Run now and then.  Expires what was never started, flags what ran past its end, and what
        an emergency left without a review."""
        now = self._now()
        out = {"expired": 0, "overrun": 0, "reviews_late": 0}
        for doc in self._repo.all():
            end = rules.when(doc["data"]["planned_end"], "e")
            try:
                if doc["state"] in ("submitted", "approved") and end < now:
                    doc["state"] = "expired"
                    self._save(doc, "expired", "system")
                    out["expired"] += 1
                elif doc["state"] == "implementing" and end + OVERRUN < now and not doc.get("overrun_told"):
                    doc["overrun_told"] = True
                    self._save(doc, "overrun", "system")
                    self._tell_owner(f"Change {doc['change_id']} is still implementing {OVERRUN} after its planned end")
                    out["overrun"] += 1
                elif (doc["state"] in ("verified", "failed", "rolled_back") and not doc["review"] and doc.get("finished")
                      and doc["data"]["category"] == "emergency" and now - datetime.fromisoformat(doc["finished"]) > timedelta(days=rules.REVIEW_DAYS)
                      and not doc.get("review_told")):
                    doc["review_told"] = True
                    self._save(doc, "review_late", "system")
                    self._tell_owner(f"Emergency change {doc['change_id']} has no review after {rules.REVIEW_DAYS} days")
                    out["reviews_late"] += 1
            except ChangeError:
                continue                                              # changed under us; the next sweep sees it
        return out

    def statistics(self) -> dict:
        rows = self._repo.all()
        finished = [d for d in rows if d.get("outcome")]
        failed = [d for d in finished if d["outcome"] in ("failed", "rolled_back")]
        by_state: dict[str, int] = {}
        for d in rows:
            by_state[d["state"]] = by_state.get(d["state"], 0) + 1
        return {"total": len(rows), "by_state": by_state, "finished": len(finished), "failed": len(failed),
                "failure_rate": round(len(failed) / len(finished), 3) if finished else None,
                "emergency": sum(1 for d in rows if d["data"]["category"] == "emergency")}
