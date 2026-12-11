"""Put a verified package onto this computer, and take it off again.

An update is one transaction: every file it replaces or deletes is copied to a backup first, the journal
says "applying" before the first write, and a failure at any point (a write, the health check, a crash
that leaves "applying" behind) puts every file back.  After a good write the state is "pending" until the
system has run well for a while (``confirm``); a system that keeps stopping while an update is pending is
rolled back by ``UpdateGuard`` without anyone being there.

Not covered, on purpose: database migrations (they are not undone by a rollback; a package never runs
them), and the updater itself and the secrets, which a package cannot touch (package.check_path).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from floormon.update import package as pkg

KEEP_BACKUPS = 3
SMOKE_TIMEOUT = 90
CRASHES_BEFORE_ROLLBACK = 3


class UpdateError(Exception):
    """A reason an update did not happen, as a short code."""


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".new{os.getpid()}")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


_UPDATE_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")


def _no_links(root: Path, rel: str) -> Path:
    """The real path of root/rel; refuses a link anywhere between root and the file (it could point outside)."""
    target = root
    for part in rel.split("/"):
        target = target / part
        if os.path.lexists(target) and (target.is_symlink() or _is_junction(target)):
            raise UpdateError("path_is_link")
    return target


def _is_junction(path: Path) -> bool:
    try:
        return bool(os.path.isjunction(path))          # Python 3.12+
    except AttributeError:
        return False


def default_check(root: Path, changed: list[str]) -> str | None:
    """None when the new files look usable, otherwise a short reason.  Every changed .py file must compile and
    the system's main modules must import with the new files in place."""
    for rel in changed:
        if rel.endswith(".py"):
            try:
                compile((root / rel).read_bytes(), rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError, OSError):
                return "compile_failed"
    try:
        done = subprocess.run([sys.executable, "-c", "import floormon.launch, floormon.server.app"], cwd=str(root),
                              capture_output=True, timeout=SMOKE_TIMEOUT, env={**os.environ, "PYTHONPATH": str(root)})
    except (OSError, subprocess.TimeoutExpired):
        return "import_failed"
    return None if done.returncode == 0 else "import_failed"


class Updater:
    def __init__(self, root: Path, data_dir: Path | None = None, public_key_path: Path | None = None,
                 check: Callable[[Path, list[str]], str | None] = default_check) -> None:
        self.root = Path(root).resolve()
        self.dir = Path(data_dir or self.root / "data" / "updates")
        self.key_path = Path(public_key_path or self.root / "deploy" / "update" / "trusted_public.key")
        self.check = check
        self.journal_path = self.dir / "journal.json"
        self._lock = threading.Lock()

    # ── journal ────────────────────────────────────────────────────────────
    def journal(self) -> dict:
        try:
            return json.loads(self.journal_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": "0.0.0", "state": "idle", "current": None, "history": []}

    def _save(self, journal: dict) -> None:
        _atomic_write(self.journal_path, json.dumps(journal, indent=1, sort_keys=True).encode("utf-8"))

    def status(self) -> dict:
        journal = self.journal()
        current = journal.get("current") or {}
        return {"version": journal["version"], "state": journal["state"], "pending_version": current.get("version"),
                "previous": current.get("previous"), "history": [h.get("note") for h in journal.get("history", [])[-5:]]}

    def _history(self, journal: dict, note: str) -> None:
        journal.setdefault("history", []).append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "note": note})
        del journal["history"][:-30]

    # ── apply ──────────────────────────────────────────────────────────────
    def verify(self, package_path: Path) -> pkg.Package:
        try:
            return pkg.verify(Path(package_path), pkg.load_public_key(self.key_path))
        except pkg.PackageError as exc:
            raise UpdateError(str(exc)) from None

    def apply(self, package_path: Path) -> dict:
        """Verify, write, check; undo everything on any failure.  Returns the new status."""
        if not self._lock.acquire(blocking=False):
            raise UpdateError("busy")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            lock = self.dir / "apply.lock"
            try:
                handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                raise UpdateError("busy") from None
            try:
                return self._apply(package_path)
            finally:
                os.close(handle)
                lock.unlink(missing_ok=True)
        finally:
            self._lock.release()

    def _apply(self, package_path: Path) -> dict:
        journal = self.journal()
        if journal["state"] in ("applying",):
            self.recover()
            journal = self.journal()
        if journal["state"] == "pending":
            raise UpdateError("previous_update_not_confirmed")        # confirm it, or roll it back, before the next
        package = self.verify(package_path)
        if pkg.version_tuple(package.version) <= pkg.version_tuple(journal["version"]):
            raise UpdateError("version_not_newer")
        targets = {rel: _no_links(self.root, rel) for rel in [*package.files, *package.delete]}
        uid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        backup = self.dir / uid
        replaced = [rel for rel in package.files if targets[rel].is_file()]
        created = [rel for rel in package.files if not targets[rel].exists()]
        deleted = [rel for rel in package.delete if targets[rel].is_file()]
        for rel in [*replaced, *deleted]:
            kept = backup / "files" / rel
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(targets[rel], kept)
        entry = {"id": uid, "version": package.version, "previous": journal["version"], "replaced": replaced,
                 "created": created, "deleted": deleted, "crashes": 0}
        journal.update({"state": "applying", "current": entry})
        self._history(journal, f"applying {package.version}")
        self._save(journal)                                       # written before the first change to the tree
        try:
            for rel, data in package.files.items():
                _atomic_write(targets[rel], data)
            for rel in deleted:
                targets[rel].unlink()
            reason = self.check(self.root, [*package.files])
            if reason:
                raise UpdateError("check_failed:" + reason)
        except BaseException as exc:
            self._restore(entry)
            journal = self.journal()
            journal.update({"state": "rolled_back", "current": None})
            self._history(journal, f"{package.version} undone ({exc if isinstance(exc, UpdateError) else type(exc).__name__})")
            self._save(journal)
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError("write_failed") from None
        journal = self.journal()
        journal.update({"state": "pending", "version": package.version})
        self._history(journal, f"{package.version} written, waiting to be confirmed")
        self._save(journal)
        self.request_restart()
        return self.status()

    # ── undo ───────────────────────────────────────────────────────────────
    def _restore(self, entry: dict) -> None:
        # The journal sits in the data folder: it is held to what a signed package may name.
        try:
            if not _UPDATE_ID.fullmatch(entry["id"]):
                raise UpdateError("journal_invalid")
            for rel in [*entry["replaced"], *entry["created"], *entry["deleted"]]:
                pkg.check_path(rel)
        except (KeyError, TypeError, pkg.PackageError):
            raise UpdateError("journal_invalid") from None
        backup = self.dir / entry["id"] / "files"
        for rel in [*entry["replaced"], *entry["deleted"]]:
            _atomic_write(_no_links(self.root, rel), (backup / rel).read_bytes())
        for rel in entry["created"]:
            target = _no_links(self.root, rel)
            if target.is_file():
                target.unlink()

    def rollback(self, why: str = "asked") -> dict:
        """Put the files of the last update back.  Works from "pending" and, for the last confirmed update, from "confirmed"."""
        journal = self.journal()
        entry = journal.get("current")
        if journal["state"] not in ("pending", "confirmed", "applying") or not entry:
            raise UpdateError("nothing_to_roll_back")
        if not (self.dir / entry["id"] / "files").exists() and (entry["replaced"] or entry["deleted"]):
            raise UpdateError("backup_missing")
        self._restore(entry)
        journal.update({"state": "rolled_back", "version": entry["previous"], "current": None})
        self._history(journal, f"{entry['version']} rolled back to {entry['previous']} ({why})")
        self._save(journal)
        self.request_restart()
        return self.status()

    def recover(self) -> bool:
        """After a crash in the middle of an update: put everything back.  True if there was something to undo."""
        journal = self.journal()
        if journal["state"] != "applying" or not journal.get("current"):
            return False
        self._restore(journal["current"])
        journal.update({"state": "rolled_back", "current": None})
        self._history(journal, "an update that did not finish was undone")
        self._save(journal)
        return True

    def confirm(self) -> dict:
        journal = self.journal()
        if journal["state"] != "pending":
            raise UpdateError("nothing_to_confirm")
        journal["state"] = "confirmed"
        self._history(journal, f"{journal['version']} confirmed")
        self._save(journal)
        self._prune(journal["current"]["id"])
        return self.status()

    def _prune(self, keep_id: str) -> None:
        folders = sorted(p for p in self.dir.iterdir() if p.is_dir())
        for old in folders[:-KEEP_BACKUPS]:
            if old.name != keep_id:
                shutil.rmtree(old, ignore_errors=True)

    # ── restart request (read by the supervisor) ───────────────────────────
    @property
    def restart_flag(self) -> Path:
        return self.dir / "restart.flag"

    def request_restart(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.restart_flag.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="ascii")


class UpdateGuard:
    """What the supervisor asks: should I restart now, is this run good enough to confirm, must I undo."""

    def __init__(self, updater: Updater) -> None:
        self.updater = updater

    def start(self) -> None:
        self.updater.recover()

    def restart_wanted(self) -> bool:
        flag = self.updater.restart_flag
        if flag.exists():
            flag.unlink(missing_ok=True)
            return True
        return False

    def healthy(self) -> None:
        if self.updater.journal()["state"] == "pending":
            self.updater.confirm()

    def crashed(self) -> bool:
        """The system stopped by itself.  True when that made us undo a pending update."""
        journal = self.updater.journal()
        if journal["state"] != "pending":
            return False
        entry = journal["current"]
        entry["crashes"] = entry.get("crashes", 0) + 1
        if entry["crashes"] >= CRASHES_BEFORE_ROLLBACK:
            self.updater.rollback(why="the system kept stopping")
            return True
        self.updater._save(journal)
        return False
