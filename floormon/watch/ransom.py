"""A look for signs of ransomware in a few folders chosen by an administrator (T-31).

It reads and never changes anything: it lists the files of each allowed folder now and then, compares
the list with the last one and counts four signs:

  changed_ext   a file that was there is gone and a file with the same name plus, or instead of, another
                ending is there (report.xlsx -> report.xlsx.locked)
  suspect_ext   new files with an ending that known ransomware leaves
  notes         new files named like a ransom note (HOW_TO_DECRYPT.txt)
  rewritten     a file that was changed and whose start now looks like random bytes where it did not
                before (Shannon entropy); types that are compressed anyway (zip, docx, jpg ...) are left out

Enough of them at once opens one security incident (detail kind "ransomware_signal") that says what was
counted and where.  It states "possible", it repairs nothing, and it does not say what to restore.  It is
a signal, not proof: a person looks.  The first look only learns what is there.  Off until an
administrator turns it on and names the folders; folders that are a whole drive or the system's own are
refused.  File names are only shown to the people who see incidents and are never sent to a model.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.files import guard

log = logging.getLogger(__name__)

SCAN_SEC = 300.0
MAX_FILES = 50000                  # per folder per look; a bigger folder is cut and says so
MAX_SAMPLE = 300                   # files whose start is read per look
MAX_BASELINE = 5000                # files whose start is read the first time, to learn what is normal
SAMPLE_BYTES = 4096
HIGH_ENTROPY = 7.4                 # bits per byte; random data is about 8, text about 4-5
LOW_ENTROPY = 6.5
COOLDOWN = timedelta(hours=1)
FOLDERS_MAX = 10
SAMPLE_NAMES = 5                   # names quoted in an incident
REPARSE = 0x400                    # a link or junction: not followed

# endings of known ransomware families and generic ones
SUSPECT_EXT = frozenset({
    "locked", "encrypted", "encrypt", "crypt", "crypted", "lockbit", "ryk", "ryuk", "conti", "wncry",
    "wcry", "wnry", "cerber", "locky", "zepto", "odin", "thor", "aesir", "osiris", "vvv", "ccc", "ecc",
    "ezz", "exx", "xtbl", "crysis", "dharma", "phobos", "akira", "blackcat", "hive", "royal", "basta",
    "medusa", "rhysida", "babyk", "djvu", "djvuu", "gandcrab", "sodinokibi", "revil", "maze", "egregor",
    "petya", "hermes", "kraken", "darkside", "avaddon", "mamba", "xorist", "kvag",
})
# a ransom note: a text or page whose name says how to get files back
_NOTE = re.compile(
    r"(how[_ -]*to[_ -]*(decrypt|recover|restore|unlock)|(decrypt|recover|restore|unlock)[_ -]*(my[_ -]*|your[_ -]*)?"
    r"(files?|data|instructions?)|ransom|readme[_ -]*(for)?[_ -]*(decrypt|restore|unlock)|"
    r"your[_ -]*files[_ -]*(are|have)|^_readme$)", re.I)
_NOTE_EXT = frozenset({"txt", "html", "hta", "htm", "rtf", "url", "bmp"})
# naturally compressed or random-looking: high entropy is normal for these
COMPRESSED = frozenset({
    "zip", "7z", "rar", "gz", "bz2", "xz", "zst", "cab", "docx", "xlsx", "pptx", "odt", "ods", "odp", "jar",
    "jpg", "jpeg", "png", "gif", "webp", "heic", "mp3", "mp4", "mkv", "avi", "mov", "m4a", "aac", "flac",
    "ogg", "webm", "pdf", "iso", "msi", "apk", "epub", "dmg", "bak", "vhdx", "vmdk", "pst", "ost", "7zip",
})
COMMON = COMPRESSED | frozenset({"txt", "csv", "doc", "xls", "ppt", "rtf", "html", "htm", "xml", "json", "log",
                                 "tmp", "bak", "old", "md", "orig", "copy", "new", "temp", "swp", "lnk"})
# thresholds, per look (documented in docs/RANSOMWARE.md)
NEED = {"changed_ext": 5, "suspect_ext": 5, "notes": 2, "rewritten": 10}      # one "how to restore files.txt" may be an ordinary document
STRONG = {"changed_ext": 20, "suspect_ext": 10, "rewritten": 50}


class RansomError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[1].lower() if "." in name.strip(".") else ""


def entropy(data: bytes) -> float:
    """Shannon entropy in bits per byte (0 to 8)."""
    if not data:
        return 0.0
    counts = [0] * 256
    for byte in data:
        counts[byte] += 1
    size = len(data)
    return -sum(c / size * math.log2(c / size) for c in counts if c)


# ── what a folder holds now ─────────────────────────────────────────────────

def snapshot(root: Path, before: dict[str, list] | None = None, *, limit: int = MAX_FILES,
             sample: int = MAX_SAMPLE) -> tuple[dict[str, list], bool]:
    """{relative name: [size, mtime_ns, entropy or None]} and whether the folder was cut at *limit*.
    The start of a changed (or new) file is read for its entropy, up to *sample* files; an unchanged
    file keeps what was learnt before.  Links are not followed.  Nothing is written."""
    found: dict[str, list] = {}
    cut = False
    wanted: list[tuple[str, str]] = []
    stack = [str(root)]
    while stack:
        here = stack.pop()
        try:
            with os.scandir(here) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & REPARSE:
                        continue
                    rel = os.path.relpath(entry.path, root).replace("\\", "/")
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        if len(found) >= limit:
                            cut = True
                            stack.clear()                    # stop walking: a bigger tree is not read in full
                            break
                        old = (before or {}).get(rel)
                        same = old is not None and old[0] == info.st_size and old[1] == info.st_mtime_ns
                        found[rel] = [info.st_size, info.st_mtime_ns, old[2] if same else None]
                        if not same and info.st_size > 0 and _ext(entry.name) not in COMPRESSED:
                            wanted.append((rel, entry.path))
        except OSError:
            continue
    for rel, path in wanted[:sample]:
        try:
            with open(path, "rb") as handle:
                found[rel][2] = round(entropy(handle.read(SAMPLE_BYTES)), 2)
        except OSError:
            continue
    return found, cut


# ── comparing two looks ─────────────────────────────────────────────────────

def _head(low: str) -> str:
    """The name without its last ending (a path, lower case)."""
    ext = _ext(low)
    return low[:-(len(ext) + 1)] if ext else low


def compare(before: dict[str, list], now: dict[str, list]) -> dict:
    """The four counts and a few names, from the last look and this one.  Pure."""
    gone = [name for name in before if name not in now]
    new = [name for name in now if name not in before]
    gone_full = {name.lower() for name in gone}
    gone_stem = {_head(name.lower()) for name in gone}
    changed, suspect, notes = [], [], []
    for name in new:
        low = name.lower()
        ext = _ext(low)
        if ext:
            head = _head(low)
            appended = head in gone_full and ext not in COMMON          # report.xlsx -> report.xlsx.locked
            replaced = head in gone_stem and ext in SUSPECT_EXT         # report.xlsx -> report.locked
            if appended or replaced:
                changed.append(name)
            if ext in SUSPECT_EXT:
                suspect.append(name)
        base = os.path.basename(low)
        if ext in _NOTE_EXT and _NOTE.search(_head(base)):
            notes.append(name)
    rewritten = []
    for name, row in now.items():
        old = before.get(name)
        if (old is not None and row[1] != old[1] and row[2] is not None and row[2] >= HIGH_ENTROPY
                and old[2] is not None and old[2] < LOW_ENTROPY):
            rewritten.append(name)
    return {"changed_ext": changed, "suspect_ext": suspect, "notes": notes, "rewritten": rewritten,
            "gone": len(gone), "new": len(new)}


def judge(counts: dict) -> str:
    """"" (nothing), "medium" or "high".  Several kinds at once, or very many, is high."""
    reached = [k for k in NEED if len(counts[k]) >= NEED[k]]
    if not reached:
        return ""
    strong = [k for k in STRONG if len(counts[k]) >= STRONG[k]]
    return "high" if strong or len(reached) >= 2 else "medium"


# ── the folders an administrator named ──────────────────────────────────────

def _forbidden() -> list[Path]:
    names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
    return [Path(os.environ[n]).resolve() for n in names if os.environ.get(n)]


DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def default_forbidden() -> list[tuple[str, str]]:
    """The places the files registry refuses (system folders, the user profile, AppData) and this
    program's own data folder: the same policy, so the two registries cannot disagree."""
    return guard.never_given(extra=[str(DATA_DIR)])


def check_folder(path: object, forbidden: list[tuple[str, str]] | None = None) -> Path:
    """A folder that may be watched: absolute, existing, not a whole drive, not a protected place, and
    a share only when it is on the local network (checked before anything is opened: opening a share
    elsewhere would hand this computer's Windows sign-in to whoever runs that server)."""
    if not isinstance(path, str) or not path.strip() or len(path) > 260 or "\x00" in path:
        raise RansomError("bad_folder")
    text = path.strip()
    if os.name == "nt":
        text = text.replace("/", "\\")
        # only a drive path or a plain \\host\share path: the extended and device forms (\\?\UNC\..., \\.\...)
        # are refused outright, and a share must be on the local network before anything is opened
        if not (guard._DRIVE.match(text) or guard._SHARE.match(text)):
            raise RansomError("bad_folder")
        if text.startswith("\\\\") and not guard.private_share(text):
            raise RansomError("share_not_local")
    folder = Path(text)
    if not folder.is_absolute():
        raise RansomError("bad_folder")
    try:
        real = folder.resolve(strict=True)
    except (OSError, RuntimeError):
        raise RansomError("folder_missing", 404) from None
    if not real.is_dir():
        raise RansomError("bad_folder")
    if real == Path(real.anchor) or len(real.parts) < 2:
        raise RansomError("whole_drive")
    for bad in _forbidden():
        if real == bad or bad in real.parents:
            raise RansomError("system_folder")
    places = default_forbidden() if forbidden is None else forbidden
    for candidate in (str(real), text):
        if any(guard.secret_name(part) for part in Path(candidate).parts[1:]):
            raise RansomError("protected_place")
        for place, rule in places:
            for p in {place, os.path.realpath(place)}:
                if guard._inside(p, candidate) or (rule == "inside" and guard._inside(candidate, p)):
                    raise RansomError("protected_place")
    return real


class RansomWatch:
    def __init__(self, folder: Path | None, store: Any, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 limit: int = MAX_FILES, sample: int = MAX_SAMPLE,
                 forbidden: list[tuple[str, str]] | None = None) -> None:
        self._dir = Path(folder) if folder else None          # None keeps everything in memory
        self._store = store
        self._now = clock
        self._limit, self._sample = limit, sample
        self._forbidden = forbidden                           # None: the default policy (default_forbidden)
        self._lock = threading.RLock()
        self._looking = threading.Lock()                      # one look at a time: /scan and the loop do not overlap
        self._settings: dict = {"on": False, "folders": [], "last": {}}
        self._snaps: dict[str, dict] = {}
        self._last_look: dict[str, dict] = {}
        if self._dir is not None:
            try:
                data = json.loads((self._dir / "settings.json").read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    kept = []
                    for item in list(data.get("folders", []))[:FOLDERS_MAX]:
                        try:                                  # a list planted in the file passes the same policy
                            if isinstance(item, dict):
                                check_folder(item.get("path"), self._forbidden)
                                kept.append({"label": str(item.get("label", ""))[:60], "path": str(item["path"])})
                        except RansomError as exc:
                            if exc.code in ("folder_missing", "cannot_save"):
                                kept.append({"label": str(item.get("label", ""))[:60], "path": str(item["path"])})   # an offline drive stays
                            else:
                                log.warning("ransom: a saved folder was dropped: %s", exc.code)
                    self._settings = {"on": data.get("on") is True, "folders": kept, "last": dict(data.get("last", {}))}
            except (OSError, ValueError):
                pass

    # ── settings ────────────────────────────────────────────────────────────

    def _save(self) -> None:
        if self._dir is None:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            (self._dir / "settings.json").write_text(json.dumps(self._settings, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.error("ransom: cannot save settings: %s", type(exc).__name__)
            raise RansomError("cannot_save", 500) from None

    def settings(self) -> dict:
        with self._lock:
            return {"on": self._settings["on"], "folders": [dict(f) for f in self._settings["folders"]],
                    "last_look": {k: dict(v) for k, v in self._last_look.items()}}

    def change(self, on: object, folders: object) -> dict:
        if not isinstance(on, bool) or not isinstance(folders, list) or len(folders) > FOLDERS_MAX:
            raise RansomError("bad_request")
        kept, seen = [], set()
        for item in folders:
            if not isinstance(item, dict):
                raise RansomError("bad_request")
            real = check_folder(item.get("path"), self._forbidden)
            label = str(item.get("label") or real.name)[:60].strip() or real.name
            if str(real).lower() in seen:
                continue
            seen.add(str(real).lower())
            kept.append({"label": label, "path": str(real)})
        with self._lock:
            old = {f["path"] for f in self._settings["folders"]}
            self._settings = {**self._settings, "on": on, "folders": kept}
            for gone in old - {f["path"] for f in kept}:
                self._snaps.pop(gone, None)
                self._settings["last"].pop(gone, None)
            self._save()
        return self.settings()

    # ── looking ─────────────────────────────────────────────────────────────

    def look(self) -> list[dict]:
        """Look at every folder once.  Returns the incidents opened.  Blocking.  A look that is already
        running is not started a second time (the answer is then nothing opened)."""
        if not self._looking.acquire(blocking=False):
            return []
        try:
            return self._look()
        finally:
            self._looking.release()

    def _look(self) -> list[dict]:
        with self._lock:
            if not self._settings["on"]:
                return []
            folders = [dict(f) for f in self._settings["folders"]]
        made = []
        for item in folders:
            root = Path(item["path"])
            if os.name == "nt" and item["path"].startswith("\\\\") and not guard.private_share(item["path"]):
                log.warning("ransom: a saved share is no longer on the local network; not looked at")   # checked again every look
                continue
            with self._lock:
                before = self._snaps.get(item["path"])
            try:
                now, cut = snapshot(root, before, limit=self._limit,
                                    sample=self._sample if before is not None else max(self._sample, MAX_BASELINE))
            except OSError:
                continue
            with self._lock:
                self._snaps[item["path"]] = now
                self._last_look[item["path"]] = {"at": self._now().isoformat(), "files": len(now), "cut": cut,
                                                 "level": ""}
            if before is None:                                    # the first look only learns
                continue
            counts = compare(before, now)
            level = judge(counts)
            with self._lock:
                self._last_look[item["path"]]["level"] = level
            if level and self._should_open(item["path"]):
                made.append(self._open(item, counts, level, cut))
        return made

    def _should_open(self, path: str) -> bool:
        now = self._now()
        stamp = self._settings["last"].get(path)
        try:
            if stamp and now - datetime.fromisoformat(stamp) < COOLDOWN:
                return False
        except ValueError:
            pass
        for open_one in self._store.list_incidents(limit=200):
            detail = getattr(open_one, "detail", None)
            if (open_one.status != "closed" and isinstance(detail, dict)
                    and detail.get("kind") == "ransomware_signal" and detail.get("folder") == path):
                return False
        return True

    def _open(self, item: dict, counts: dict, level: str, cut: bool) -> dict:
        numbers = {k: len(counts[k]) for k in NEED}
        parts = [f"{n} {text}" for k, text in (("changed_ext", "file(s) now with another ending"),
                                               ("suspect_ext", "new file(s) with a ransomware-type ending"),
                                               ("notes", "file(s) named like a ransom note"),
                                               ("rewritten", "file(s) rewritten with random-looking content"))
                 if (n := numbers[k])]
        summary = f"Possible ransomware activity in {item['label']}: " + ", ".join(parts) + ". Nothing was changed"
        names = []
        for key in ("notes", "suspect_ext", "changed_ext", "rewritten"):
            names += [n for n in counts[key] if n not in names][:SAMPLE_NAMES]
        detail = {"kind": "ransomware_signal", "folder": item["path"], "label": item["label"], "level": level,
                  "counts": numbers, "sample": names[:SAMPLE_NAMES * 2], "cut": cut,
                  "thresholds": NEED, "at": self._now().isoformat()}
        incident = self._store.open_incident(summary, [], None, None, detail)
        with self._lock:
            self._settings["last"][item["path"]] = self._now().isoformat()
            self._save()
        return {"folder": item["path"], "level": level, "incident": str(incident), "counts": numbers}


async def watch_ransom(watch: RansomWatch, every: float = SCAN_SEC) -> None:
    """Look while the server runs (when switched on)."""
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(watch.look)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            log.warning("ransom: look failed: %s", type(exc).__name__)
