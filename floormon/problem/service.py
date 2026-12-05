"""Problems: the cause behind incidents that keep coming back.

    open -> investigating -> known_error -> resolved -> closed          rejected (not a problem / a duplicate)

A *known error* is a problem whose root cause is written down and that has a workaround people can use
now; it is shown to IT staff when the same thing happens again.  A cause counts as *confirmed* only when
someone other than the person who wrote it has read the evidence.  A problem is *resolved* when a change
(floormon/change) that fixed it finished well, or when the fix needed no change and says so; it is
*closed* only after a quiet period in which the same pattern did not come back.  If it did, it is opened
again.  Nothing here changes a system.  A pattern from the insight counts (T-18b) can become a problem
with one call; what it was counted from is copied from the system, not from the request.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.change.repo import Conflict
from floormon.change.rules import ChangeError, text as _text

WRITERS = ("it_staff", "it_admin")
DECIDERS = ("it_admin",)
OPEN_STATES = ("open", "investigating", "known_error", "resolved")
QUIET_DAYS = 14                 # resolved, and the pattern stays away this long: closed
REVIEW_DAYS = 90                # a known error is looked at again after this long
MIN_CAUSE = 20
MIN_WORKAROUND = 20
LINKS_MAX = 200
UUID_LIKE = re.compile(r"^[0-9a-fA-F-]{8,40}$")
DEVICE_KEY = re.compile(r"^[A-Za-z0-9 ._:/-]{1,80}$")


class ProblemError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def t(value: Any, name: str, *, required: bool = True, limit: int = 2000) -> str:
    try:
        return _text(value, name, required=required, limit=limit)
    except ChangeError as exc:
        raise ProblemError(exc.code) from None


class Problems:
    def __init__(self, repo: Any, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 audit: Callable[..., None] = lambda event, **fields: None,
                 tell_owner: Callable[[str], None] = lambda message: None,
                 signals: Callable[[], list[dict]] = lambda: [],
                 change_of: Callable[[str], dict | None] = lambda change_id: None) -> None:
        self._repo = repo
        self._now = clock
        self._audit = audit
        self._tell_owner = tell_owner
        self._signals = signals
        self._change_of = change_of

    def ready(self) -> bool:
        return bool(self._repo.ready())

    # ── helpers ────────────────────────────────────────────────────────────
    def _get(self, problem_id: object) -> dict:
        doc = self._repo.get(problem_id) if isinstance(problem_id, str) and len(problem_id) == 12 else None
        if doc is None:
            raise ProblemError("not_found", 404)
        return doc

    def _save(self, doc: dict, event: str, by: str, note: str = "") -> dict:
        expected = doc["rev"]
        doc["rev"] = expected + 1
        doc["updated"] = self._now().isoformat()
        doc["events"].append({"ts": doc["updated"], "by": by, "event": event, "note": note[:300]})
        try:
            self._repo.update(doc, expected)
        except Conflict:
            raise ProblemError("changed_meanwhile", 409) from None
        self._audit(f"problem_{event}", problem=doc["problem_id"], by=by, state=doc["state"])
        return doc

    @staticmethod
    def _writer(role: str) -> None:
        if role not in WRITERS:
            raise ProblemError("not_allowed", 403)

    def _new(self, by: str, fields: dict, key: str = "") -> dict:
        now = self._now().isoformat()
        doc = {"problem_id": secrets.token_hex(6), "rev": 1, "state": "open", "created_by": by, "signal_key": key,
               "title": t(fields.get("title"), "title", limit=140), "description": t(fields.get("description"), "description"),
               "subject": t(fields.get("subject", ""), "subject", required=False, limit=80),
               "incidents": [], "tickets": [], "owner": "", "workaround": "", "root_cause": "", "cause": None,
               "fix": None, "seen": [], "review_by": "", "created": now, "updated": now, "resolved_at": "", "events": []}
        doc["events"].append({"ts": now, "by": by, "event": "created", "note": ""})
        return doc

    # ── making ─────────────────────────────────────────────────────────────
    def create(self, *, by: str, role: str, fields: object) -> dict:
        self._writer(role)
        if not isinstance(fields, dict):
            raise ProblemError("bad_fields")
        doc = self._new(by, fields)
        self._repo.insert(doc)
        self._audit("problem_created", problem=doc["problem_id"], by=by)
        return doc

    def candidates(self) -> list[dict]:
        """Repeated patterns the system has counted that no open problem covers yet."""
        covered = {p["signal_key"] for p in self._repo.all() if p["signal_key"] and p["state"] in OPEN_STATES}
        out = []
        for found in self._signals():
            key = self._key(found)
            if key not in covered:
                out.append({"key": key, "kind": found["kind"], "subject": found["subject"], "count": found["count"],
                            "previous": found["previous"], "days": found["days"], "level": found.get("level", ""),
                            "tickets": len(found.get("tickets", [])), "incidents": len(found.get("incidents", []))})
        return out

    @staticmethod
    def _key(found: dict) -> str:
        return f"{found['kind']}|{found['subject']}"

    def from_signal(self, *, by: str, role: str, key: str) -> dict:
        """The counts and the records it came from are read here, never taken from the caller."""
        self._writer(role)
        found = next((f for f in self._signals() if isinstance(key, str) and self._key(f) == key), None)
        if found is None:
            raise ProblemError("no_such_pattern", 404)
        if any(p["signal_key"] == key and p["state"] in OPEN_STATES for p in self._repo.all()):
            raise ProblemError("already_a_problem", 409)
        subject = str(found["subject"] or "")[:80]
        what = found["kind"].replace("_", " ")
        title = f"Repeated: {found['count']} {what}" + (f" on {subject}" if subject else "")
        before = f" ({found['previous']} in the {found['days']} days before)" if found.get("previous") is not None else ""
        doc = self._new(by, {"title": title[:140], "description": f"Counted {found['count']} in the last {found['days']} days{before}. Kind: {found['kind']}.",
                             "subject": subject}, key)
        doc["incidents"] = [str(i) for i in found.get("incidents", [])][:LINKS_MAX]
        doc["tickets"] = [int(i) for i in found.get("tickets", []) if isinstance(i, int)][:LINKS_MAX]
        self._repo.insert(doc)
        self._audit("problem_created", problem=doc["problem_id"], by=by, signal=key)
        return doc

    # ── working on it ──────────────────────────────────────────────────────
    def link(self, problem_id: str, *, by: str, role: str, incidents: object = (), tickets: object = ()) -> dict:
        self._writer(role)
        doc = self._get(problem_id)
        if doc["state"] in ("closed", "rejected"):
            raise ProblemError("finished", 409)
        if not isinstance(incidents, (list, tuple)) or not isinstance(tickets, (list, tuple)):
            raise ProblemError("bad_links")
        for i in incidents:
            if not isinstance(i, str) or not UUID_LIKE.match(i):
                raise ProblemError("bad_links")
        for i in tickets:
            if isinstance(i, bool) or not isinstance(i, int) or i < 1:
                raise ProblemError("bad_links")
        doc["incidents"] = sorted({*doc["incidents"], *incidents})[:LINKS_MAX]
        doc["tickets"] = sorted({*doc["tickets"], *tickets})[:LINKS_MAX]
        return self._save(doc, "linked", by)

    def investigate(self, problem_id: str, *, by: str, role: str, owner: str = "") -> dict:
        self._writer(role)
        doc = self._get(problem_id)
        if doc["state"] != "open":
            raise ProblemError("not_open", 409)
        doc["state"], doc["owner"] = "investigating", t(owner or by, "owner", limit=80)
        return self._save(doc, "investigating", by)

    def note_cause(self, problem_id: str, *, by: str, role: str, root_cause: object, workaround: object = "") -> dict:
        """Write what is believed to be the cause (and the workaround).  Any change of the cause text takes the confirmation away."""
        self._writer(role)
        doc = self._get(problem_id)
        if doc["state"] not in ("investigating", "known_error"):
            raise ProblemError("not_investigating", 409)
        cause = t(root_cause, "root_cause")
        if cause != doc["root_cause"]:
            doc["cause"] = None
        doc["root_cause"] = cause
        if workaround not in ("", None):
            doc["workaround"] = t(workaround, "workaround")
        return self._save(doc, "cause_noted", by)

    def known_error(self, problem_id: str, *, by: str, role: str) -> dict:
        """Cause and workaround are both written down: from now on people are told the workaround."""
        self._writer(role)
        doc = self._get(problem_id)
        if doc["state"] != "investigating":
            raise ProblemError("not_investigating", 409)
        if len(doc["root_cause"]) < MIN_CAUSE or len(doc["workaround"]) < MIN_WORKAROUND:
            raise ProblemError("cause_and_workaround_needed", 422)
        doc["state"] = "known_error"
        doc["review_by"] = (self._now() + timedelta(days=REVIEW_DAYS)).date().isoformat()
        return self._save(doc, "known_error", by)

    def confirm_cause(self, problem_id: str, *, by: str, role: str, evidence: object) -> dict:
        if role not in DECIDERS:
            raise ProblemError("not_allowed", 403)
        doc = self._get(problem_id)
        if doc["state"] not in ("investigating", "known_error"):
            raise ProblemError("not_investigating", 409)
        if not doc["root_cause"]:
            raise ProblemError("no_cause_yet", 409)
        last_writer = next((e["by"] for e in reversed(doc["events"]) if e["event"] == "cause_noted"), "")
        if by == last_writer:
            raise ProblemError("author_cannot_confirm", 403)
        doc["cause"] = {"by": by, "ts": self._now().isoformat(), "evidence": t(evidence, "evidence", limit=1000)}
        return self._save(doc, "cause_confirmed", by)

    def resolve(self, problem_id: str, *, by: str, role: str, fix_change: str = "", fix_note: str = "") -> dict:
        """The fix is a change that finished well, or a note saying why no change was needed."""
        self._writer(role)
        doc = self._get(problem_id)
        if doc["state"] not in ("investigating", "known_error"):
            raise ProblemError("not_investigating", 409)
        if not doc["cause"]:
            raise ProblemError("cause_not_confirmed", 422)
        fix: dict
        if fix_change:
            found = self._change_of(fix_change) if isinstance(fix_change, str) else None
            if found is None:
                raise ProblemError("no_such_change", 404)
            if found.get("state") not in ("verified", "closed") or found.get("outcome") != "ok":
                raise ProblemError("change_not_finished_well", 409)
            fix = {"change": fix_change, "note": ""}
        else:
            fix = {"change": "", "note": t(fix_note, "fix_note", limit=500)}
            if len(fix["note"]) < MIN_CAUSE:
                raise ProblemError("bad_fix_note")
        doc["fix"] = fix
        doc["seen"] = sorted(self._sources(doc))                    # what the pattern was counted from up to now
        doc["state"] = "resolved"
        doc["resolved_at"] = self._now().isoformat()
        return self._save(doc, "resolved", by)

    def reject(self, problem_id: str, *, by: str, role: str, reason: object) -> dict:
        if role not in DECIDERS:
            raise ProblemError("not_allowed", 403)
        doc = self._get(problem_id)
        if doc["state"] not in ("open", "investigating"):
            raise ProblemError("cannot_reject", 409)
        doc["state"] = "rejected"
        return self._save(doc, "rejected", by, t(reason, "reason", limit=300))

    def close(self, problem_id: str, *, by: str, role: str) -> dict:
        if role not in DECIDERS:
            raise ProblemError("not_allowed", 403)
        doc = self._get(problem_id)
        if doc["state"] != "resolved":
            raise ProblemError("not_resolved", 409)
        if self._recurred(doc):
            return self._reopen(doc, by, "the pattern is back")
        if self._now() - datetime.fromisoformat(doc["resolved_at"]) < timedelta(days=QUIET_DAYS):
            raise ProblemError("too_soon", 409)
        doc["state"] = "closed"
        return self._save(doc, "closed", by)

    @staticmethod
    def _ids(found: dict) -> set[str]:
        return {f"i:{i}" for i in found.get("incidents", [])} | {f"t:{i}" for i in found.get("tickets", [])}

    def _sources(self, doc: dict) -> set[str]:
        """The incidents and tickets this problem is linked to plus the ones its pattern is counted from right now."""
        mine = {f"i:{i}" for i in doc["incidents"]} | {f"t:{i}" for i in doc["tickets"]}
        for found in self._signals():
            if doc["signal_key"] and self._key(found) == doc["signal_key"]:
                mine |= self._ids(found)
        return mine

    def _recurred(self, doc: dict) -> bool:
        """The pattern is still being counted and it now includes an incident or ticket that was not there when the fix was made.
        A pattern that is merely still inside its look-back window (made of the same old records) has not come back."""
        if not doc["signal_key"]:
            return False
        known = set(doc.get("seen") or []) | {f"i:{i}" for i in doc["incidents"]} | {f"t:{i}" for i in doc["tickets"]}
        return any(self._key(f) == doc["signal_key"] and self._ids(f) - known for f in self._signals())

    def _reopen(self, doc: dict, by: str, why: str) -> dict:
        doc["state"], doc["fix"], doc["resolved_at"], doc["cause"] = "investigating", None, "", None
        doc["reopened"] = doc.get("reopened", 0) + 1
        self._save(doc, "reopened", by, why)
        raise ProblemError("recurred", 409)

    # ── looking ────────────────────────────────────────────────────────────
    def get(self, problem_id: str) -> dict:
        return self._get(problem_id)

    def board(self, state: str | None = None) -> list[dict]:
        rows = self._repo.all()
        if state:
            rows = [p for p in rows if p["state"] == state]
        rows.sort(key=lambda p: (-(len(p["incidents"]) + len(p["tickets"])), p["created"]))
        return [{"problem_id": p["problem_id"], "state": p["state"], "title": p["title"], "subject": p["subject"], "owner": p["owner"],
                 "links": len(p["incidents"]) + len(p["tickets"]), "review_by": p["review_by"], "confirmed": bool(p["cause"]),
                 "reopened": p.get("reopened", 0), "updated": p["updated"]} for p in rows]

    def known_errors(self, subject: str = "") -> list[dict]:
        """What staff should be told when the same thing happens again: the workaround, never an instruction to a system."""
        wanted = subject.strip().lower()
        return [{"problem_id": p["problem_id"], "title": p["title"], "subject": p["subject"], "workaround": p["workaround"],
                 "root_cause": p["root_cause"], "confirmed": bool(p["cause"]), "review_by": p["review_by"]}
                for p in self._repo.all()
                if p["state"] == "known_error" and (not wanted or wanted in p["subject"].lower())]

    def sweep(self) -> dict:
        """Run now and then: a resolved problem whose pattern came back is opened again; a quiet one is closed;
        a known error that was not looked at for a long time is flagged to the owner once."""
        out = {"reopened": 0, "closed": 0, "reviews_due": 0}
        today = self._now().date().isoformat()
        for doc in self._repo.all():
            try:
                if doc["state"] == "resolved":
                    if self._recurred(doc):
                        try:
                            self._reopen(doc, "system", "the pattern is back")
                        except ProblemError:
                            out["reopened"] += 1
                    elif self._now() - datetime.fromisoformat(doc["resolved_at"]) >= timedelta(days=QUIET_DAYS) and doc["signal_key"]:
                        doc["state"] = "closed"
                        self._save(doc, "closed", "system", "quiet period over")
                        out["closed"] += 1
                elif doc["state"] == "known_error" and doc["review_by"] and doc["review_by"] <= today and not doc.get("review_told"):
                    doc["review_told"] = True
                    self._save(doc, "review_due", "system")
                    self._tell_owner(f"Known error {doc['problem_id']} ({doc['title'][:60]}) is due for review")
                    out["reviews_due"] += 1
            except ProblemError:
                continue
        return out

    def statistics(self) -> dict:
        rows = self._repo.all()
        by_state: dict[str, int] = {}
        for p in rows:
            by_state[p["state"]] = by_state.get(p["state"], 0) + 1
        return {"total": len(rows), "by_state": by_state, "known_errors": by_state.get("known_error", 0),
                "reopened": sum(1 for p in rows if p.get("reopened")), "unconfirmed_known_errors": sum(
                    1 for p in rows if p["state"] == "known_error" and not p["cause"])}
