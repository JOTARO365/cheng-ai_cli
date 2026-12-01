"""A short profile of the staff member who reported a ticket.

It saves the AI asking the same things again, without sending old conversations:
the department, what IT noted about the person's setup, and their last finished
tickets with what was done.  The entries are worked out from the tickets each
time, only from tickets IT closed and only this person's own; nothing the AI says
is kept in it.  Only IT's choices are stored here: a note, entries left out, or no
profile for this person.  The person's name is never part of what is sent.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable

from floormon.work.rules import WorkError
from floormon.work.triage import redact

log = logging.getLogger(__name__)

NOTE_MAX = 500
TEXT_MAX = 1500               # of the whole block that is sent
ENTRIES_SENT = 5
ENTRIES_SHOWN = 10
LOOKED_BACK = 100
HIDDEN_MAX = 200


def _fresh() -> dict:
    return {"use": True, "note": "", "hidden": []}


def _valid(entry: object) -> bool:
    return (isinstance(entry, dict) and type(entry.get("use")) is bool
            and isinstance(entry.get("note"), str) and isinstance(entry.get("hidden"), list)
            and all(type(n) is int for n in entry["hidden"]))


class Profiles:
    def __init__(self, path: Path | None, work: Any, *,
                 person: Callable[[str], dict | None],
                 jobs: Callable[[int], list[dict]] = lambda ticket_id: []) -> None:
        """*person* gives {"dept": ...} for an active staff member, otherwise None."""
        self.path = path
        self._work = work
        self._person = person
        self._jobs = jobs
        self._lock = threading.RLock()
        self._people: dict[str, dict] = {}
        self.damaged = False
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            people = json.loads(self.path.read_text(encoding="utf-8"))["people"]
            if not isinstance(people, dict) or not all(map(_valid, people.values())):
                raise ValueError("people")
            self._people = people
        except (OSError, ValueError, TypeError, KeyError):
            # Someone may have been switched off in there: send no profile at all.
            log.error("profiles: the file is damaged; no profile is sent until it is repaired")
            self.damaged = True

    def _save(self, people: dict) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".tmp")
                staging.write_text(json.dumps({"people": people}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise WorkError("cannot_save", 500) from None
        self._people = people

    # ── reading ─────────────────────────────────────────────────────────────

    def _done_work(self, ticket_id: int) -> dict:
        """What the system knows was done about a finished ticket."""
        known = self._work.knowledge
        note = known.reviewed_fix(ticket_id) if known is not None else ""
        sent = ""
        if not note and self._work.triage.ready():
            sent = next((p["reply"] for p in self._work.repo.rounds_of(ticket_id)[::-1]
                         if p["status"] == "approved" and p["reply"]), "")
        worked = [j["runbook"] for j in self._jobs(ticket_id) if j.get("status") == "done"]
        return {"note": redact(note, 240), "sent": redact(sent, 160),
                "work": list(dict.fromkeys(worked))}

    @staticmethod
    def _said(done: dict) -> str:
        """The same, as the AI reads it."""
        parts = [("Fix noted by IT: " + done["note"]) if done["note"] else "",
                 ("Message IT sent: " + done["sent"]) if done["sent"] else "",
                 ("Computer work done: " + ", ".join(done["work"])) if done["work"] else ""]
        return "; ".join(part for part in parts if part)

    def _entries(self, creator: str, current: int, hidden: list[int], limit: int,
                 with_hidden: bool) -> list[dict]:
        found = []
        for ticket in self._work.repo.tickets_by(creator, LOOKED_BACK):
            number = ticket["ticket_id"]
            if ticket["status"] != "done" or number == current:
                continue
            if number in hidden and not with_hidden:
                continue
            closed = ticket.get("closed_at")
            found.append({"ticket_id": number, "title": redact(ticket["title"], 120),
                          "closed": closed.date().isoformat() if closed else "",
                          **self._done_work(number), "hidden": number in hidden})
            if len(found) >= limit:
                break
        return found

    def _of(self, ticket_id: int) -> tuple[dict, dict | None]:
        ticket = self._work.repo.get_ticket(ticket_id)
        if ticket is None:
            raise WorkError("not_found", 404)
        return ticket, self._person(ticket.get("created_by", ""))

    def _text(self, ticket: dict, person: dict, kept: dict) -> str:
        if self.damaged or not kept["use"]:
            return ""
        lines = []
        if person.get("dept"):
            lines.append("Department: " + redact(person["dept"], 60))
        if kept["note"]:
            lines.append("Noted by IT: " + redact(kept["note"], NOTE_MAX))
        entries = self._entries(ticket["created_by"], ticket["ticket_id"], kept["hidden"],
                                ENTRIES_SENT, False)
        room = TEXT_MAX - sum(len(line) + 1 for line in lines)
        past = []
        for entry in entries:
            said = self._said(entry)
            line = f"- {entry['closed']} {entry['title']}" + (f" | {said}" if said else "")
            room -= len(line) + 1
            if room < 0:
                break
            past.append(line)
        if past:
            lines += ["Earlier tickets of this person that IT closed, newest first:", *past]
        return "<requester_profile>\n" + "\n".join(lines) + "\n</requester_profile>" if lines else ""

    def text(self, ticket: dict) -> str:
        """What goes along with this ticket about its reporter, or ""."""
        person = self._person(ticket.get("created_by", ""))
        if person is None:
            return ""
        with self._lock:
            kept = self._people.get(ticket["created_by"], _fresh())
            return self._text(ticket, person, kept)

    def view(self, ticket_id: int) -> dict:
        """For IT: the profile of whoever reported this ticket."""
        ticket, person = self._of(ticket_id)
        if person is None:
            return {"has": False, "damaged": self.damaged}
        with self._lock:
            kept = self._people.get(ticket["created_by"], _fresh())
            return {"has": True, "damaged": self.damaged, "use": kept["use"], "note": kept["note"],
                    "dept": person.get("dept", ""),
                    "entries": self._entries(ticket["created_by"], ticket_id, kept["hidden"],
                                             ENTRIES_SHOWN, True)}

    # ── IT's choices ────────────────────────────────────────────────────────

    def change(self, ticket_id: int, data: dict) -> list[str]:
        """Change one person's profile, found through a ticket of theirs.  Returns the
        names of what changed."""
        ticket, person = self._of(ticket_id)
        if person is None:
            raise WorkError("no_profile", 409)
        if self.damaged:
            raise WorkError("profile_damaged", 409)
        creator = ticket["created_by"]
        with self._lock:
            kept = dict(self._people.get(creator, _fresh()))
            changed = []
            if "use" in data:
                if type(data["use"]) is not bool:
                    raise WorkError("bad_request")
                kept["use"] = data["use"]
                changed.append("use")
            if "note" in data:
                note = data["note"]
                if not isinstance(note, str) or "\x00" in note:
                    raise WorkError("bad_request")
                if len(note) > NOTE_MAX:
                    raise WorkError("too_long")
                kept["note"] = note.encode("utf-8", "replace").decode("utf-8").strip()
                changed.append("note")
            for key in ("hide", "show"):
                if key not in data:
                    continue
                number = data[key]
                other = self._work.repo.get_ticket(number) if type(number) is int else None
                if other is None or other.get("created_by") != creator:
                    raise WorkError("not_found", 404)
                left_out = [n for n in kept["hidden"] if n != number]
                if key == "hide":
                    left_out.append(number)
                kept["hidden"] = left_out[-HIDDEN_MAX:]
                changed.append(key)
            if not changed:
                raise WorkError("bad_request")
            self._save({**self._people, creator: kept})
        return changed
