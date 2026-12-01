"""The registered folders, what of a file may go to the AI, and proposed changes.

IT registers folders as "read" or "edit".  Lines that may hold a secret never
leave the machine.  The AI proposes replacements; they change a file only when an
approver applies them, and only if the file is still the one it saw.  Proposals
are held in memory (they contain file text) and lapse after an hour; folders are
kept in a JSON file.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.files import guard
from floormon.files.guard import FileDenied
from floormon.work.triage import clean

log = logging.getLogger(__name__)

FOLDERS_MAX = 30
NAME_MAX = 80
MODES = ("read", "edit")
SEND_MAX = 40_000                 # characters of one file that may go to the AI
CHANGES_MAX = 10
PIECE_MAX = 4000
PROPOSALS_MAX = 20
LAPSE = timedelta(hours=1)

HIDDEN = "[line hidden: may hold a secret]"
MARKS = (HIDDEN, "[ip]", "[email]")
_SECRET_LINE = re.compile(
    r"(?i)(passw|passphrase|passcode|(?<![a-z])pass\s*[:=\"']|pwd|secret|token|api[_.-]?key|"
    r"access[_.-]?key|private[_.-]?key|client[_.-]?key|account[_.-]?key|(?<![a-z])key\s*[:=]|"
    r"community|authorization|bearer\s|connection[_.-]?string|credential|(?<![a-z])pin\s*[:=]|"
    r"รหัสผ่าน|พาสเวิร์ด|://[^/\s:@]+:[^/\s@]+@|[A-Za-z0-9+/_-]{40,})")
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*(PRIVATE KEY|CERTIFICATE)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_OPEN_END = (":", "=", "|", "{", "[", "(", chr(92))      # the value follows below
# Control characters and the invisible ones that hide or reorder text.
_CONTROL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\x7f\\u200b-\\u200f\\u2028-\\u202e\\u2060-\\u2069\\ufeff]")
_TAG = re.compile(r"(?i)<(?=\s*/?\s*file_content)")


def hidden_lines(lines: list[str]) -> set[int]:
    """Which lines may hold a secret; one that ends "open" takes the next with it."""
    found: set[int] = set()
    for index, line in enumerate(lines):
        if _SECRET_LINE.search(line):
            found.add(index)
            end = line.rstrip()
            if end.endswith(_OPEN_END) or (end.endswith(">") and "</" not in end):
                found.add(index + 1)
    return {i for i in found if i < len(lines)}


def shown_text(text: str, addresses: bool) -> tuple[str, int]:
    """(the text as it may leave the machine, how many lines were hidden)."""
    if _PEM.search(text):
        raise FileDenied("holds_key")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    hidden = hidden_lines(lines)
    out = []
    for index, line in enumerate(lines):
        if index in hidden:
            out.append(HIDDEN)
            continue
        line = _CONTROL.sub(" ", line)
        if not addresses:
            line = _IPV4.sub("[ip]", _EMAIL.sub("[email]", line))
        out.append(_TAG.sub("‹", line))          # the file cannot close its own box
    return "\n".join(out), len(hidden)


def _secrets_of(text: str) -> list[str]:
    lines = text.split("\n")
    return [lines[i] for i in sorted(hidden_lines(lines))]


class FileAccess:
    def __init__(self, folder: Path | None, *, forbidden: list[tuple[str, str]],
                 clock: Callable[[], datetime] | None = None) -> None:
        self.folder = folder                      # None: memory only, and no changes
        self.forbidden = forbidden
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._folders: list[dict] = []
        self._next = 1
        self._proposals: dict[int, dict] = {}
        self._number = 0
        self._load()

    # ── the registered folders ──────────────────────────────────────────────

    def _file(self) -> Path | None:
        return self.folder / "folders.json" if self.folder else None

    def _load(self) -> None:
        path = self._file()
        if path is None or not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = [r for r in data["folders"]
                    if isinstance(r, dict) and type(r.get("id")) is int
                    and isinstance(r.get("path"), str) and isinstance(r.get("name"), str)
                    and r.get("mode") in MODES]
            self._folders, self._next = rows, max([data.get("next", 1)] + [r["id"] + 1 for r in rows])
        except (OSError, ValueError, TypeError, KeyError):
            # Nothing is allowed until someone registers again; the file is kept.
            log.error("files: the folder list is damaged; it was set aside")
            try:
                os.replace(path, path.with_name(path.name + ".unreadable"))
            except OSError:
                pass

    def _save(self, folders: list[dict], upcoming: int) -> None:
        path = self._file()
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                staging = path.with_name(path.name + ".tmp")
                staging.write_text(json.dumps({"folders": folders, "next": upcoming},
                                              ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staging, path)
            except OSError:
                raise FileDenied("cannot_save", 500) from None
        self._folders, self._next = folders, upcoming

    def folders(self) -> list[dict]:
        with self._lock:
            rows = [dict(r) for r in self._folders]
        for row in rows:
            try:
                guard.check_folder(row["path"], self.forbidden)
                row["problem"] = ""
            except FileDenied as exc:
                row["problem"] = exc.code
        return rows

    def add(self, actor: str, name: object, path: object, mode: object) -> dict:
        label = clean(name, NAME_MAX) if isinstance(name, str) else ""
        if not label:
            raise FileDenied("name_required", 400)
        if mode not in MODES:
            raise FileDenied("bad_request", 400)
        real = guard.check_folder(path, self.forbidden)
        with self._lock:
            if len(self._folders) >= FOLDERS_MAX:
                raise FileDenied("too_many", 409)
            if any(os.path.normcase(r["path"]) == os.path.normcase(real) for r in self._folders):
                raise FileDenied("already_registered", 409)
            row = {"id": self._next, "name": label, "path": real, "mode": mode,
                   "added_by": actor, "added_at": self._clock().isoformat()}
            self._save(self._folders + [row], self._next + 1)
            return dict(row)

    def remove(self, number: int) -> dict:
        with self._lock:
            row = self._folder(number)
            self._save([r for r in self._folders if r["id"] != number], self._next)
            for proposal in self._proposals.values():
                if proposal["folder_id"] == number and proposal["status"] == "pending":
                    proposal["status"] = "cancelled"
            return dict(row)

    def _folder(self, number: object) -> dict:
        found = next((r for r in self._folders if type(number) is int and r["id"] == number), None)
        if found is None:
            raise FileDenied("not_found", 404)
        return found

    # ── reading ─────────────────────────────────────────────────────────────

    def files(self, number: int) -> dict:
        with self._lock:
            root = self._folder(number)["path"]
        found, more = guard.list_files(root, self.forbidden)
        return {"files": found, "more": more}

    def read(self, number: object, relative: object, addresses: bool) -> dict:
        """Exactly what would go to the AI about one file."""
        with self._lock:
            folder = dict(self._folder(number))
        text, mark = guard.read_text(folder["path"], relative, self.forbidden)
        shown, hidden = shown_text(text, addresses)
        if len(shown) > SEND_MAX:
            raise FileDenied("too_long_to_send", 413)
        return {"folder_id": folder["id"], "folder": folder["name"], "mode": folder["mode"],
                "path": str(relative).replace("\\", "/"), "text": shown, "hidden": hidden,
                "fingerprint": mark}

    # ── changes ─────────────────────────────────────────────────────────────

    @staticmethod
    def _apply(text: str, changes: list[dict]) -> str:
        for change in changes:
            if text.count(change["find"]) != 1:
                raise FileDenied("change_not_unique", 422)
            text = text.replace(change["find"], change["replace"], 1)
        return text

    def _current(self, folder: dict, relative: str, fingerprint: str) -> str:
        text, mark = guard.read_text(folder["path"], relative, self.forbidden)
        if mark != fingerprint:
            raise FileDenied("changed", 409)
        return text.replace("\r\n", "\n")

    def propose(self, actor: str, number: object, relative: str, fingerprint: str,
                changes: object, explanation: str) -> dict:
        """Check what the AI wants to change and keep it for an approver."""
        with self._lock:
            folder = dict(self._folder(number))
        if folder["mode"] != "edit":
            raise FileDenied("read_only")
        if not isinstance(changes, list) or not 1 <= len(changes) <= CHANGES_MAX:
            raise FileDenied("bad_changes", 422)
        checked = []
        for change in changes:
            if not isinstance(change, dict):
                raise FileDenied("bad_changes", 422)
            find, replace = change.get("find"), change.get("replace")
            if not isinstance(find, str) or not isinstance(replace, str) or not find:
                raise FileDenied("bad_changes", 422)
            find, replace = find.replace("\r\n", "\n"), replace.replace("\r\n", "\n")
            if len(find) > PIECE_MAX or len(replace) > PIECE_MAX or _CONTROL.search(replace):
                raise FileDenied("bad_changes", 422)
            if any(mark in find or mark in replace for mark in MARKS):
                raise FileDenied("touches_hidden", 422)
            checked.append({"find": find, "replace": replace})
        old = self._current(folder, relative, fingerprint)
        new = self._apply(old, checked)
        if new == old:
            raise FileDenied("nothing_changes", 422)
        if _secrets_of(old) != _secrets_of(new) or _PEM.search(new):
            raise FileDenied("touches_secret", 422)
        # The approver stays on this machine, so sees addresses as they are.
        before, _ = shown_text(old, True)
        after, _ = shown_text(new, True)
        diff = list(difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=3))[2:]
        if not diff:                              # only hidden or masked text would differ
            raise FileDenied("touches_hidden", 422)
        with self._lock:
            self._number += 1
            row = {"id": self._number, "folder_id": folder["id"], "folder": folder["name"],
                   "path": relative, "fingerprint": fingerprint, "changes": checked,
                   "diff": diff, "explanation": explanation, "by": actor,
                   "at": self._clock(), "status": "pending"}
            self._proposals[row["id"]] = row
            for old_number in sorted(self._proposals)[:-PROPOSALS_MAX]:
                del self._proposals[old_number]
            return self._public(row)

    @staticmethod
    def _public(row: dict) -> dict:
        keys = ("id", "folder_id", "folder", "path", "diff", "explanation", "by", "status")
        return {**{k: row[k] for k in keys}, "at": row["at"].isoformat()}

    def waiting(self) -> list[dict]:
        with self._lock:
            now = self._clock()
            return [self._public(r) for r in self._proposals.values()
                    if r["status"] == "pending" and now - r["at"] <= LAPSE]

    def _pending(self, number: int) -> dict:
        row = self._proposals.get(number)
        if row is None:
            raise FileDenied("not_found", 404)
        if row["status"] != "pending":
            raise FileDenied("already_decided", 409)
        if self._clock() - row["at"] > LAPSE:
            row["status"] = "lapsed"
            raise FileDenied("expired", 409)
        return row

    def reject(self, number: int) -> dict:
        with self._lock:
            row = self._pending(number)
            row["status"] = "rejected"
            return self._public(row)

    def apply(self, number: int) -> tuple[dict, str]:
        """(the proposal, the name of the copy of the old file)."""
        with self._lock:
            row = self._pending(number)
            folder = self._folder(row["folder_id"])
            if folder["mode"] != "edit":
                raise FileDenied("read_only")
            if self.folder is None:
                raise FileDenied("cannot_back_up", 500)
            old = self._current(folder, row["path"], row["fingerprint"])
            new = self._apply(old, row["changes"])
            stamp = self._clock().strftime("%Y%m%d-%H%M%S-%f")
            name = f"{stamp}-{row['id']}-{row['path'].split('/')[-1][-80:]}.bak"
            guard.write_text(folder["path"], row["path"], new, row["fingerprint"],
                             self.folder / "backups" / name, self.forbidden)
            row["status"] = "applied"
            return self._public(row), name
