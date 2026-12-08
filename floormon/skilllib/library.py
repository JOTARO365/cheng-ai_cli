"""The card library (T-50), in a JSON file for now (the PostgreSQL tables `fm_problem`/`fm_skill` with row-level policy per department are NOT made: there is no
usable database in this environment — see docs/SKILLLIB_DESIGN.md).

 - problems: a repeat of the same fingerprint adds to `count`; it never makes a second row
 - a department finds its own cards and the active `global` ones; it never finds another department's, even by id
 - a card goes `global` only through `promote`, which asks the caller's check of an approval for that exact card and version
 - the stats of a card are counted here, from outcomes; a success rate is shown only from `MIN_SAMPLE` uses."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Callable

from floormon.skilllib.card import Card, CardError, load, make

MIN_SAMPLE = 5
FAIL_STREAK = 3
CARDS_MAX, PROBLEMS_MAX = 2000, 20000


class Library:
    def __init__(self, path: Path | None, *, tools: dict[str, dict], approved: Callable[[str, str], bool] = lambda approval_id, what: False,
                 audit: Callable[..., None] = lambda event, **f: None, today: Callable[[], date] = date.today, seal_key: bytes | None = None) -> None:
        """*seal_key*: with a key, every stored card carries an HMAC over its department, status, tier and hash.  Someone who edits the file (even one who
        recomputes the hash, or flips `draft` to `active`) cannot make a valid seal without the key, and such a card is refused on load.  Without a key there
        is only the hash, which guards against accidents and tools, not against a person who can write the file.  Production should always give a key."""
        self._path, self._tools, self._approved, self._audit, self._today, self._key = path, tools, approved, audit, today, seal_key
        self._lock = threading.RLock()
        self._cards: dict[str, dict] = {}                         # id -> stored row (fields + status + hash + stats)
        self._problems: dict[tuple[str, str], dict] = {}          # (dept, fingerprint) -> {"count", "last"}
        self.rejected: list[str] = []                             # ids of stored cards that failed their check on load
        if path is not None and Path(path).is_file():
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            for row in data.get("cards", []) if isinstance(data, dict) else []:
                try:
                    load(row, tools=tools)
                    if self._key is not None and not hmac.compare_digest(str(row.get("seal", "")), self._seal(row)):
                        raise CardError("bad_seal")
                except CardError:
                    self.rejected.append(str(row.get("id", "?"))[:64] if isinstance(row, dict) else "?")
                    continue
                self._cards[row["id"]] = row
            for p in data.get("problems", []) if isinstance(data, dict) else []:
                if isinstance(p, dict) and isinstance(p.get("dept"), str) and isinstance(p.get("fingerprint"), str) and type(p.get("count")) is int:
                    self._problems[(p["dept"], p["fingerprint"])] = {"count": p["count"], "last": str(p.get("last", ""))[:10]}

    def _seal(self, row: dict) -> str:
        msg = "\n".join(str(row.get(k, "")) for k in ("id", "dept", "status", "tier", "version", "content_hash")).encode("utf-8")
        return hmac.new(self._key or b"", msg, hashlib.sha256).hexdigest()

    def _save(self) -> None:
        if self._key is not None:
            for row in self._cards.values():
                row["seal"] = self._seal(row)
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {"cards": list(self._cards.values()), "problems": [{"dept": d, "fingerprint": f, **v} for (d, f), v in self._problems.items()]}
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, self._path)

    # ── problems ────────────────────────────────────────────────────────────

    def note_problem(self, dept: str, fingerprint: str) -> int:
        with self._lock:
            key = (dept, fingerprint)
            if key not in self._problems and len(self._problems) >= PROBLEMS_MAX:
                raise CardError("too_many")
            row = self._problems.setdefault(key, {"count": 0, "last": ""})
            row["count"] += 1
            row["last"] = self._today().isoformat()
            self._save()
            return row["count"]

    def problem_count(self, dept: str, fingerprint: str) -> int:
        return self._problems.get((dept, fingerprint), {}).get("count", 0)

    # ── cards ───────────────────────────────────────────────────────────────

    def add(self, body: dict, *, status: str = "draft") -> Card:
        """New cards enter as `draft`; only `activate` makes one usable."""
        if status != "draft":
            raise CardError("must_start_as_draft")
        card = make(body, status="draft", tools=self._tools)
        with self._lock:
            if card.id in self._cards or len(self._cards) >= CARDS_MAX:
                raise CardError("cannot_add")
            self._cards[card.id] = {**card.to_dict(), "stats": {"used": 0, "ok": 0, "fail": 0, "streak_fail": 0}, "flag": ""}
            self._save()
        self._audit("card_added", card=card.id, dept=card.dept)
        return card

    def _row(self, dept: str, card_id: str) -> dict:
        row = self._cards.get(card_id)
        if row is None or (row["dept"] != dept and not (row["dept"] == "global" and row["status"] == "active")):
            raise CardError("not_found")                          # another department's card looks the same as no card
        return row

    def get(self, dept: str, card_id: str) -> Card:
        with self._lock:
            return load(self._row(dept, card_id), tools=self._tools)

    def activate(self, dept: str, card_id: str, approvers: list[tuple[str, str]], *, step_up: bool = False,
                 notify_owner: Callable[[str, str], None] = lambda card, why: None) -> None:
        """Make a card usable.  *approvers*: (who, role) pairs.  The more a card can do, the more it takes (AF §5.25):
        tier A (only reads)       one administrator (or the owner)
        tier B (small changes)    one administrator with a fresh step-up, and the owner is told
        tier C/D (accounts, policy, leaves the company)   an administrator AND the owner, two different people."""
        with self._lock:
            row = self._cards.get(card_id)
            if row is None or row["dept"] != dept or row["status"] == "deprecated":
                raise CardError("not_found")
            people = {who: role for who, role in approvers if isinstance(who, str) and who}
            admins = [w for w, r in people.items() if r in ("it_admin", "owner")]
            owners = [w for w, r in people.items() if r == "owner"]
            tier = row["tier"]
            if tier == "A":
                ok = bool(admins)
            elif tier == "B":
                ok = bool(admins) and step_up
            else:
                ok = bool(owners) and len(set(people)) >= 2 and any(r == "it_admin" for r in people.values())
            if not ok:
                raise CardError("approver_not_enough")
            row["status"] = "active"
            self._save()
        if tier == "B":
            notify_owner(card_id, "a tier B card was activated")
        self._audit("card_activated", card=card_id, dept=dept, tier=tier, approvers=sorted(people))

    def deprecate(self, dept: str, card_id: str) -> None:
        with self._lock:
            row = self._cards.get(card_id)
            if row is None or row["dept"] != dept:
                raise CardError("not_found")
            row["status"] = "deprecated"
            self._save()

    def promote(self, card_id: str, approval_id: str) -> None:
        """Make a department's card global.  Needs an approval for exactly this card and version, checked by the caller's `approved`."""
        with self._lock:
            row = self._cards.get(card_id)
            if row is None or row["status"] != "active" or row["dept"] == "global":
                raise CardError("not_found")
            if not approval_id or not self._approved(approval_id, f"{card_id}@{row['version']}:{row['content_hash']}"):
                raise CardError("approval_needed")
            body = {k: row[k] for k in ("id", "title", "version", "fingerprint", "steps", "provenance", "review_due")}
            promoted = make({**body, "dept": "global"}, status="active", tools=self._tools)
            row.update({**promoted.to_dict()})
            self._save()
        self._audit("card_promoted", card=card_id)

    def find(self, dept: str, fp: str) -> Card | None:
        """The active card of this department (or a global one) for this problem; the department's own wins."""
        with self._lock:
            hits = [r for r in self._cards.values() if r["fingerprint"] == fp and r["status"] == "active" and r["dept"] in (dept, "global")]
            hits.sort(key=lambda r: (r["dept"] != dept, -r["version"]))
            return load(hits[0], tools=self._tools) if hits else None

    def search(self, dept: str, text: str = "") -> list[dict]:
        text = text.lower()
        with self._lock:
            return [{"id": r["id"], "title": r["title"], "dept": r["dept"], "status": r["status"], "tier": r["tier"]} for r in self._cards.values()
                    if (r["dept"] == dept or (r["dept"] == "global" and r["status"] == "active")) and text in r["title"].lower()]

    # ── outcomes ────────────────────────────────────────────────────────────

    def record(self, dept: str, card_id: str, ok: bool) -> None:
        with self._lock:
            row = self._row(dept, card_id)
            st = row["stats"]
            st["used"] += 1
            st["ok" if ok else "fail"] += 1
            st["streak_fail"] = 0 if ok else st["streak_fail"] + 1
            if st["streak_fail"] >= FAIL_STREAK:
                row["flag"] = "review: failed several times in a row"
            self._save()

    def due_for_review(self, dept: str, card_id: str) -> bool:
        row = self._row(dept, card_id)
        return bool(row["review_due"]) and row["review_due"] <= self._today().isoformat()

    def stats(self, dept: str, card_id: str) -> dict:
        """The counts, and a success rate only when there are enough uses to mean something."""
        with self._lock:
            row = self._row(dept, card_id)
            st = dict(row["stats"])
            st["success_rate"] = round(st["ok"] / st["used"], 2) if st["used"] >= MIN_SAMPLE else None
            st["flag"] = row["flag"] or ("review: due date passed" if self.due_for_review(dept, card_id) else "")
            return st
