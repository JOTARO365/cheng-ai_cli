"""Files that go with a ticket: what staff attach, what IT puts back.

A file is never opened here.  It is kept as bytes under a number, next to a note of
what the checker program (floormon.sandbox, the same one File Doctor uses) found.
Names are only labels: nothing built from a name ever reaches the disk.  IT can
download a file (as an opaque download, never shown inline), delete it, or ask for
the formulas that look typed over in a workbook to be put back as a new file.

What the AI reads about a file is the kind, the size and the checker's findings.  Not
the name, not the content.

Limits: a file is kept until IT deletes it (nothing removes it when the ticket
closes); the checker is the only thing that reads it; a ticket holds at most
FILES_MAX files of staff and FIXED_MAX restored ones.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from floormon.sandbox import runner
from floormon.work import rules
from floormon.work.rules import WorkError
from floormon.work.triage import clean

log = logging.getLogger(__name__)
_UNCHECKED = object()      # `_store` makes the report itself unless a caller already did, outside the lock

EXTENSIONS = ("xlsx", "xlsm", "docx", "pptx", "pdf", "csv", "txt", "png", "jpg", "jpeg")
SIZE_MAX = 10 * 1024 * 1024
FILES_MAX = 3
FIXED_MAX = 3
NAME_MAX = 120
AT_ONCE = 2
_ID = re.compile(r"^[0-9a-f]{16}$")
_TYPED_OVER = "formula_typed_over"
_FORMULA_CODES = (_TYPED_OVER, "formula_cleared", "formula_maybe_typed_over")
_ARCHIVE_CODES = ("contents_table_missing", "part_checksum", "part_cut_short", "part_damaged")
_ARCHIVES = ("xlsx", "xlsm", "docx", "pptx")
_WORD = re.compile(r"[^a-z0-9_]")
_SHEET_PART = re.compile(r"^xl/worksheets/[A-Za-z0-9_.-]{1,60}\.xml( [A-Z]{1,3}[1-9][0-9]{0,6})*( \.\.\.)?$")
SUMMARY_CODES_MAX = 12


def _name_of(raw: object) -> str:
    """A label to show: the last part of what was sent, plain characters only."""
    text = clean(raw, 600).replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r"[<>:\"|?*\x00-\x1f]", "_", text).strip(" .")[:NAME_MAX]


def _extension(name: str) -> str:
    return os.path.splitext(name)[1].lstrip(".").lower()


class Attachments:
    """*root* is the folder that holds them; None keeps them in memory (tests, the lab)."""

    def __init__(self, root: Path | None, work: Any, *,
                 clock: Callable[[], float] = time.time, checker: Any = runner) -> None:
        self._root = Path(root) if root is not None else None
        self._work = work
        self._clock = clock
        self._checker = checker
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._memory: dict[tuple[int, str], tuple[dict, bytes]] = {}

    # ── storage ─────────────────────────────────────────────────────────────

    def _folder(self, ticket_id: int) -> Path:
        assert self._root is not None and type(ticket_id) is int and ticket_id > 0
        return self._root / f"t{ticket_id}"

    def _write(self, ticket_id: int, meta: dict, data: bytes) -> None:
        if self._root is None:
            self._memory[(ticket_id, meta["id"])] = (meta, data)
            return
        folder = self._folder(ticket_id)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for suffix, body in ((".bin", data), (".json", json.dumps(meta, ensure_ascii=False).encode("utf-8"))):
                target = folder / f"{meta['id']}{suffix}"
                staging = folder / f"{meta['id']}{suffix}.tmp"
                staging.write_bytes(body)
                os.replace(staging, target)
        except OSError:
            raise WorkError("cannot_save", 500) from None

    def _born(self, ticket_id: int) -> int | None:
        """When the ticket with this number was opened.  A number can come round again (an older
        database restored beside newer files), and its files are not the new ticket's."""
        ticket = self._work.repo.get_ticket(ticket_id)
        made = ticket.get("created_at") if ticket else None
        return int(made.timestamp()) if hasattr(made, "timestamp") else None

    def _metas(self, ticket_id: int) -> list[dict]:
        born = self._born(ticket_id)
        return [m for m in self._all_metas(ticket_id) if born is None or m.get("born") in (None, born)]

    def _all_metas(self, ticket_id: int) -> list[dict]:
        if self._root is None:
            return sorted((m for (t, _), (m, _) in self._memory.items() if t == ticket_id), key=lambda m: m["at"])
        folder = self._folder(ticket_id)
        found = []
        if folder.is_dir():
            for path in folder.glob("*.json"):
                if not _ID.match(path.stem):
                    continue
                try:
                    meta = json.loads(path.read_text(encoding="utf-8"))
                    if meta.get("id") == path.stem and isinstance(meta.get("name"), str):
                        found.append(meta)
                except (OSError, ValueError):
                    log.warning("attachments: unreadable note %s", path.name)
        return sorted(found, key=lambda m: m.get("at", 0))

    def _meta(self, ticket_id: int, file_id: str) -> dict:
        if not (type(file_id) is str and _ID.match(file_id)):
            raise WorkError("not_found", 404)
        found = next((m for m in self._metas(ticket_id) if m["id"] == file_id), None)
        if found is None:
            raise WorkError("not_found", 404)
        return found

    def _bytes(self, ticket_id: int, file_id: str) -> bytes:
        if self._root is None:
            return self._memory[(ticket_id, file_id)][1]
        path = self._folder(ticket_id) / f"{file_id}.bin"
        try:
            if path.is_symlink() or not path.is_file():
                raise WorkError("not_found", 404)
            return path.read_bytes()
        except OSError:
            raise WorkError("not_found", 404) from None

    def _ticket(self, ticket_id: int) -> dict:
        ticket = self._work.repo.get_ticket(ticket_id) if type(ticket_id) is int else None
        if ticket is None:
            raise WorkError("not_found", 404)
        return ticket

    # ── adding ──────────────────────────────────────────────────────────────

    def _checked(self, data: bytes, name: str) -> dict | None:
        """The checker's findings, or None when it cannot look (not built, busy, failed)."""
        if not self._slots.acquire(blocking=False):
            raise WorkError("busy", 429)
        try:
            return self._checker.check(data, name)
        except self._checker.CheckError as exc:
            log.warning("attachments: checker: %s", exc.code)
            return None
        finally:
            self._slots.release()

    def _store(self, ticket_id: int, name: str, data: bytes, *, by: str, origin: str,
               source: str = "", report: object = _UNCHECKED) -> dict:
        if report is _UNCHECKED:
            report = self._checked(data, name)
        meta = {"id": secrets.token_hex(8), "name": name, "ext": _extension(name), "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "by": by, "at": self._clock(),
                "origin": origin, "source": source, "report": report, "born": self._born(ticket_id)}
        self._write(ticket_id, meta, data)
        return meta

    def add(self, ticket_id: int, by: str, raw_name: object, data: bytes, *, only_own: bool) -> dict:
        """Attach a file.  With *only_own* the ticket must be *by*'s and still open (staff)."""
        ticket = self._ticket(ticket_id)
        if only_own and (ticket.get("created_by") != by or ticket["status"] in rules.TICKET_ENDED):
            raise WorkError("not_found", 404)
        name = _name_of(raw_name)
        if not name or _extension(name) not in EXTENSIONS:
            raise WorkError("file_type", 415)
        if not data:
            raise WorkError("empty_file", 400)
        if len(data) > SIZE_MAX:
            raise WorkError("file_too_large", 413)
        with self._lock:
            if sum(m["origin"] == "staff" for m in self._metas(ticket_id)) >= FILES_MAX:
                raise WorkError("too_many_files", 409)
        report = self._checked(data, name)              # the slow part (a subprocess) runs outside the lock
        with self._lock:                                # and the count is looked at again before it is written
            if sum(m["origin"] == "staff" for m in self._metas(ticket_id)) >= FILES_MAX:
                raise WorkError("too_many_files", 409)
            return self._public(self._store(ticket_id, name, data, by=by, origin="staff", report=report))

    # ── what is shown ───────────────────────────────────────────────────────

    @staticmethod
    def _public(meta: dict) -> dict:
        report = meta.get("report")
        findings = []
        if isinstance(report, dict):
            findings = [{"severity": f["severity"], "code": f["code"], "part": f["part"], "count": f["count"]}
                        for f in report["findings"]]
        return {"id": meta["id"], "name": meta["name"], "ext": meta["ext"], "size": meta["size"],
                "by": meta["by"], "at": meta["at"], "origin": meta["origin"], "source": meta.get("source", ""),
                "checked": isinstance(report, dict), "kind": report["kind"] if isinstance(report, dict) else "",
                "findings": findings, "shared": bool(meta.get("shared")),
                "restorable": meta["ext"] == "xlsx" and any(f["code"] in _FORMULA_CODES for f in findings),
                "rescuable": meta["ext"] in _ARCHIVES and any(f["code"] in _ARCHIVE_CODES for f in findings)}

    def files(self, ticket_id: int) -> list[dict]:
        self._ticket(ticket_id)
        return [self._public(m) for m in self._metas(ticket_id)]

    def mine(self, ticket_id: int, by: str) -> list[dict]:
        """For the person who reported it: name, size and whether it arrived.  No findings."""
        ticket = self._ticket(ticket_id)
        if ticket.get("created_by") != by:
            raise WorkError("not_found", 404)
        return [{"id": m["id"], "name": m["name"], "size": m["size"], "at": m["at"],
                 "from_it": m["origin"] != "staff"}
                for m in self._metas(ticket_id) if m["origin"] == "staff" or (m["origin"] == "fixed" and m.get("shared"))]

    def read_shared(self, ticket_id: int, file_id: str, by: str) -> tuple[dict, bytes]:
        """A file IT chose to give back, for the person who reported the ticket."""
        ticket = self._ticket(ticket_id)
        meta = self._meta(ticket_id, file_id)
        if ticket.get("created_by") != by or meta["origin"] != "fixed" or not meta.get("shared"):
            raise WorkError("not_found", 404)
        return meta, self._bytes(ticket_id, file_id)

    def share(self, ticket_id: int, file_id: str, on: bool = True) -> dict:
        """Let the person who reported the ticket download this copy (or stop letting them).
        Only the copies this system made (restored or rescued), never what staff sent."""
        meta = self._meta(ticket_id, file_id)
        if meta["origin"] != "fixed":
            raise WorkError("not_shareable", 409)
        with self._lock:
            meta["shared"] = bool(on)
            if self._root is None:
                self._memory[(ticket_id, file_id)] = (meta, self._memory[(ticket_id, file_id)][1])
            else:
                target = self._folder(ticket_id) / f"{file_id}.json"
                staging = target.with_name(target.name + ".tmp")
                try:
                    staging.write_bytes(json.dumps(meta, ensure_ascii=False).encode("utf-8"))
                    os.replace(staging, target)
                except OSError:
                    raise WorkError("cannot_save", 500) from None
        return self._public(meta)

    def read(self, ticket_id: int, file_id: str) -> tuple[dict, bytes]:
        meta = self._meta(ticket_id, file_id)
        return self._public(meta), self._bytes(ticket_id, file_id)

    def delete(self, ticket_id: int, file_id: str) -> dict:
        meta = self._meta(ticket_id, file_id)
        with self._lock:
            if self._root is None:
                self._memory.pop((ticket_id, file_id), None)
            else:
                for suffix in (".bin", ".json"):
                    try:
                        (self._folder(ticket_id) / f"{file_id}{suffix}").unlink()
                    except FileNotFoundError:
                        pass
                    except OSError:
                        raise WorkError("cannot_save", 500) from None
        return self._public(meta)

    # ── for the AI ──────────────────────────────────────────────────────────

    def text(self, ticket_id: int) -> str:
        """What goes to the AI about the files of this ticket: kind, size and findings."""
        lines = []
        for m in self._metas(ticket_id):
            report = m.get("report")
            if not isinstance(report, dict):
                lines.append(f"- {m['ext']}, {max(1, m['size'] // 1024)} KB: not checked")
                continue
            codes = []
            for f in report["findings"][:SUMMARY_CODES_MAX]:
                code = _WORD.sub("", str(f["code"]).lower())[:40]
                piece = f"{code} ({f['severity']}" + (f", {f['count']}" if f["count"] else "") + ")"
                if f["code"] == _TYPED_OVER and _SHEET_PART.match(f["part"]):
                    piece = f"{code} at {' '.join(f['part'].split(' ')[1:])} ({f['severity']}, {f['count']} cells)"
                codes.append(piece)
            what = "; ".join(codes) if codes else "nothing wrong found"
            lines.append(f"- {m['ext']}{' (restored copy)' if m['origin'] == 'fixed' else ''}, "
                         f"{max(1, m['size'] // 1024)} KB, looks like {_WORD.sub('', str(report['kind']).lower())[:20]}: {what}")
        if not lines:
            return ""
        return ("<attachment_reports>\nFiles on this ticket, as a checker program saw them (names and "
                "content are not shown):\n" + "\n".join(lines) + "\n</attachment_reports>")

    # ── putting formulas back ───────────────────────────────────────────────

    def proposals(self, ticket_id: int, file_id: str) -> dict:
        meta = self._meta(ticket_id, file_id)
        if meta["ext"] != "xlsx":
            raise WorkError("not_a_workbook", 409)
        if not self._slots.acquire(blocking=False):
            raise WorkError("busy", 429)
        try:
            return self._checker.propose(self._bytes(ticket_id, file_id))
        except self._checker.CheckError as exc:
            raise WorkError(exc.code, exc.status) from None
        finally:
            self._slots.release()

    def restore(self, ticket_id: int, file_id: str, cells: list[tuple[str, str]], by: str) -> dict:
        """A new file, a copy of this one with the chosen formulas put back."""
        meta = self._meta(ticket_id, file_id)
        if meta["ext"] != "xlsx":
            raise WorkError("not_a_workbook", 409)
        with self._lock:
            if sum(m["origin"] == "fixed" for m in self._metas(ticket_id)) >= FIXED_MAX:
                raise WorkError("too_many_files", 409)
        if not self._slots.acquire(blocking=False):
            raise WorkError("busy", 429)
        try:
            new, _ = self._checker.apply(self._bytes(ticket_id, file_id), cells)
        except self._checker.CheckError as exc:
            raise WorkError(exc.code, exc.status) from None
        finally:
            self._slots.release()
        stem = os.path.splitext(meta["name"])[0][: NAME_MAX - 12]
        name = f"{stem}.fixed.xlsx"
        report = self._checked(new, name)               # subprocesses run outside the lock
        with self._lock:
            if sum(m["origin"] == "fixed" for m in self._metas(ticket_id)) >= FIXED_MAX:
                raise WorkError("too_many_files", 409)
            return self._public(self._store(ticket_id, name, new, by=by, origin="fixed", source=file_id, report=report))

    def rescue(self, ticket_id: int, file_id: str, by: str) -> dict:
        """A new file made of the parts of a damaged archive that still read.  Parts that cannot
        be unpacked are left out; nothing is made up.  Kept next to the original."""
        meta = self._meta(ticket_id, file_id)
        if meta["ext"] not in _ARCHIVES:
            raise WorkError("not_a_workbook", 409)
        with self._lock:
            if sum(m["origin"] == "fixed" for m in self._metas(ticket_id)) >= FIXED_MAX:
                raise WorkError("too_many_files", 409)
        if not self._slots.acquire(blocking=False):
            raise WorkError("busy", 429)
        try:
            new, said = self._checker.rescue(self._bytes(ticket_id, file_id))
        except self._checker.CheckError as exc:
            raise WorkError(exc.code, exc.status) from None
        finally:
            self._slots.release()
        stem = os.path.splitext(meta["name"])[0][: NAME_MAX - 14]
        name = f"{stem}.rescued.{meta['ext']}"
        report = self._checked(new, name)               # subprocesses run outside the lock
        with self._lock:
            if sum(m["origin"] == "fixed" for m in self._metas(ticket_id)) >= FIXED_MAX:
                raise WorkError("too_many_files", 409)
            made = self._store(ticket_id, name, new, by=by, origin="fixed", source=file_id, report=report)
            return {"file": self._public(made), "kept": said["kept"], "lost": said["lost_count"],
                    "resummed": said["resummed_count"]}
