"""Scanning the company's own code: folders the owner registers, read and never run.

Two things come out of a folder.  What the system finds by itself (a password written
into a file, a private key, a copy of a database) is "confirmed" and needs no AI.  A
small choice of source files, with the secrets it knows masked, is what an AI may be
asked to read; the people see the list before anything is sent.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from floormon.files import guard
from floormon.hardening.redaction import scrub

log = logging.getLogger(__name__)

FOLDERS_MAX = 10
NAME_MAX = 60
WALK_MAX = 3000            # files looked at in one folder
DEPTH_MAX = 12
READ_MAX = 200 * 1024
FOUND_MAX = 40             # confirmed findings kept
SEND_FILES = 30
SEND_PER_FILE = 12_000     # characters
SEND_TOTAL = 90_000
LINE_MAX = 4000
BYTES_MAX = 60_000_000     # characters read in one scan
LOOK_SEC = 60.0

CODE = (".py", ".js", ".ts", ".jsx", ".tsx", ".php", ".java", ".cs", ".go", ".rb", ".rs", ".c", ".cpp", ".h",
        ".ps1", ".psm1", ".bat", ".cmd", ".sh", ".sql", ".vb", ".asp", ".aspx", ".jsp", ".html", ".htm", ".inc")
SETTINGS = (".json", ".ini", ".cfg", ".conf", ".config", ".yaml", ".yml", ".toml", ".xml", ".properties", ".env")
DATA_COPIES = (".bak", ".dump", ".sqlite", ".sqlite3", ".db", ".mdb", ".accdb", ".bacpac")
KEYS = (".pem", ".key", ".pfx", ".p12", ".ppk", ".jks", ".keystore", ".kdbx")
KEY_NAMES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
SKIP = {".git", ".svn", ".hg", "node_modules", "vendor", "__pycache__", ".venv", "venv", "$recycle.bin",
        "system volume information"}                                       # outside libraries and history
NAMES_ONLY = {".ssh", ".aws", ".azure", ".gnupg", "dist", "build", "target", "bin", "obj", "packages"}

_WORDS = r"(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key|private[_-]?key|client[_-]?secret)"
_LITERAL = r"([\"'])((?:(?!\1)[^\\]|\\.){4,200})\1"
_ASSIGN = re.compile(r"(?i)" + _WORDS + r"[\w'\"\]]{0,30}(?:\s*:\s*[A-Za-z][\w\[\]|]{0,30})?\s*(?:===?|!==?|=>|[:=])\s*" + _LITERAL)
_DEFINE = re.compile(r"(?i)define\(\s*([\"'])[^\"']{0,40}(?:pass|pwd|secret|key|token)[^\"']{0,40}\1\s*,\s*([\"'])([^\"']{4,200})\2")
_FALLBACK = re.compile(r"(?i)" + _WORDS + r"[^;]{0,60}?(?:\|\||\?\?|\?:|getenv\([^,()]{1,60},|environ\.get\([^,()]{1,60},)\s*([\"'])((?:(?!\1)[^\\]){4,200})\1")
_IDENTIFIED = re.compile(r"(?i)identified\s+by\s+([\"'])([^\"']{4,200})\1")
_CONNECT = re.compile(r"(?i)\b(?:password|pwd)=([^;\"'\s&<>${}%]{4,200})(?=[;\"'])")
_URL = re.compile(r"://[^/\s:@'\"]{1,80}:([^/\s@'\"]{3,200})@")
_PLAIN = re.compile(r"(?i)^\s*[\w.-]{0,40}" + _WORDS + r"[\w.-]{0,40}\s*[=:]\s*([^\s#;\"']{4,200})\s*$")
_CALL = re.compile(r"(?i)(mysqli?_connect|new\s+mysqli|new\s+PDO|pg_connect|sqlsrv_connect|ldap_bind|NetworkCredential|SqlCredential|pymysql\.connect|\.Authenticate)\s*\(")
_QUOTED = re.compile(r"([\"'`])((?:(?!\1)[^\\]|\\.)*)\1")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KNOWN = re.compile(r"\b(?:AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,})\b")
_EMPTY = ("password", "passwd", "none", "null", "true", "false", "secret", "token")

# Masking errs on the side of hiding: on a line that has to do with signing in, every quoted
# text is hidden unless it plainly is not a secret.
_SENSITIVE = re.compile(r"(?i)(pass|pwd|(?<![a-z])pw(?![a-z])|secret|token|key|salt|(?<![a-z])pin(?![a-z])|credential|authori[sz]ation|"
                        r"identified\s+by|connect|login|authenticate|getenv|environ|process\.env|values\s*\(|mysqli|new\s+PDO|ldap_bind|"
                        r"net\s+use|sqlcmd|curl|securestring)")
_FIELDS = {"password", "passwd", "pwd", "pass", "username", "user", "name", "email", "token", "key", "secret", "login", "id",
           "db_password", "db_pass", "db_user", "db_host", "api_key", "apikey", "authorization", "content-type", "utf-8", "post", "get"}
_SQL = re.compile(r"(?i)^\s*(select|insert\s+into|update|delete\s+from)\b")
_FILE_NAME = re.compile(r"(?i)^(?:location:\s*)?[\w./-]+\.(php|aspx?|jsp|html?|js|css|inc)$")
_VARIABLE = re.compile(r"\$\{?[A-Za-z_]\w*\}?(\[[^\]]{0,40}\])?")
_GIVEN = re.compile(r"(=>|[=:]|\?\?|\|\||\?:)\s*$")                      # the text before a literal makes it a value
_ARGUMENTS = (re.compile(r"(?i)\bsqlcmd\b.*?\s-P\s*(\S+)"), re.compile(r"(?i)\s-u\s+[^\s:\"']+:(\S+)"),
              re.compile(r"(?i)\bnet\s+use\s+(?:\S+\s+)?\\\\\S+\s+(?!/)(\S+)"),
              re.compile(r"(?i)\bauthorization:\s*(?:basic|bearer)\s+([^\s\"']+)"),
              re.compile(r"(?i)\s-pass(?:word)?\s+(?![$\"'(])(\S+)"), re.compile(r"(?i)identified\s+by\s+(?![\"'])([^\s;]+)"))

# What makes a source file worth reading for security.
_NAMES = re.compile(r"(?i)(login|signin|auth|session|user|admin|upload|download|file|api|db|database|query|config|setting|permission|role|passw|reset|payment|order)")
_RISKY = re.compile(r"(?i)(\bselect\b.{0,80}\bfrom\b|\binsert\s+into\b|\bupdate\b.{0,60}\bset\b|\$_(get|post|request|files|cookie)|\brequest\.|\bexec\(|\beval\(|\bsystem\(|shell_exec|Process\.Start|Invoke-Expression|move_uploaded_file|innerHTML|password|session_start)")


class CodeError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _real_value(value: str) -> bool:
    """Whether this looks like a secret itself and not a label, a name or a blank to fill in."""
    low = value.lower()
    if (not value.isascii() or " " in value or low in _EMPTY or value.startswith(("{", "<")) or _VARIABLE.fullmatch(value)
            or re.fullmatch(r"%\w+%", value)
            or any(mark in low for mark in ("${", "{{", "xxx", "***", "your_", "your-", "<your", "example", "process.env", "env("))):
        return False
    return not (re.fullmatch(r"[A-Za-z_.-]+", value) and re.search(r"(?i)pass|pwd|token|secret|key", value))


def _secrets(line: str, settings: bool) -> list[tuple[int, int]]:
    """Where in the line a secret plainly stands: what is reported as found."""
    spans = []
    patterns = ((_ASSIGN, 2), (_DEFINE, 3), (_FALLBACK, 2), (_IDENTIFIED, 2), (_CONNECT, 1), (_URL, 1))
    for pattern, group in patterns + (((_PLAIN, 1),) if settings else ()):
        spans += [m.span(group) for m in pattern.finditer(line) if _real_value(m.group(group))]
    called = _CALL.search(line)
    if called:                          # mysqli("host", "user", "password"): the third, or the last of two
        texts = list(_QUOTED.finditer(line, called.end()))
        if len(texts) >= 2:
            chosen = texts[2] if len(texts) >= 3 else texts[-1]
            if len(chosen.group(2)) >= 4 and _real_value(chosen.group(2)):
                spans.append(chosen.span(2))
    spans += [m.span() for m in _KNOWN.finditer(line)]
    return spans


def _to_hide(line: str, sensitive: bool) -> list[tuple[int, int]]:
    spans = _secrets(line, False)
    for pattern in _ARGUMENTS:
        spans += [m.span(1) for m in pattern.finditer(line)]
    for found in _QUOTED.finditer(line):
        quote, text, (start, stop) = found.group(1), found.group(2), found.span(2)
        if len(text) < 3 or (quote != "'" and _VARIABLE.fullmatch(text)):
            continue
        if (8 <= len(text) <= 120 and not re.search(r"[\s/\\<>()\[\]]", text)       # looks like a password anywhere
                and all(re.search(kind, text) for kind in (r"[A-Za-z]", r"\d", r"[!@#$%^&*]"))):
            spans.append((start, stop))
            continue
        if not sensitive:
            continue
        if _SQL.match(text):            # the statement is what is reviewed; the values in it are not needed
            spans += [(start + v.start(1), start + v.end(1)) for v in re.finditer(r"'([^'$\{]+)'", text)]
            continue
        # pieces a statement is glued together from, names of fields and of files
        piece = re.fullmatch(r"[\s'\"=(),.;%]*", text) or (
            re.search(r"=\s*'$", text) and re.match(r"\s*('|where\b|and\b|or\b|\))", text, re.I))
        plain = text.lower() in _FIELDS or _FILE_NAME.match(text)
        if not (piece or (plain and not _GIVEN.search(line[:found.start()]))):
            spans.append((start, stop))
    return spans


def _apply(line: str, spans: list[tuple[int, int]]) -> tuple[str, int]:
    merged: list[list[int]] = []
    for start, stop in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], stop)
        elif stop > start:
            merged.append([start, stop])
    for start, stop in reversed(merged):
        line = line[:start] + "[secret]" + line[stop:]
    washed = scrub(line)
    return washed, len(merged) + (1 if washed != line else 0)


def mask_lines(lines: list[str]) -> list[tuple[str, int]]:
    """Each line as it may be sent, with how many places were hidden.  A statement that goes
    on over several lines, or a text block, stays hidden to its end."""
    out: list[tuple[str, int]] = []
    carry, until = 0, ""
    for raw in lines:
        line = raw[:LINE_MAX]
        if until:
            if line.strip().startswith(until):
                until = ""
                out.append(_apply(line, _to_hide(line, True)))
            else:
                out.append(("[secret]", 1))
            continue
        sensitive = bool(_SENSITIVE.search(line)) or carry > 0
        out.append(_apply(line, _to_hide(line, sensitive)))
        if sensitive:
            block = re.search(r"<<<\s*[\"']?(\w+)", line)
            here = re.search(r"@([\"'])\s*$", line)
            if block:
                until = block.group(1)
            elif here:
                until = here.group(1) + "@"
        goes_on = (line.rstrip().endswith(("(", ",", "=", ">", ".", "+", "|", "?", ":", "\\", "["))
                   or line.count("(") > line.count(")"))
        carry = (carry - 1 if carry > 0 else 8) if sensitive and goes_on else 0
    return out


def mask(line: str, settings: bool = False) -> tuple[str, int]:
    return mask_lines([line])[0]


def _read(path: str) -> str | None:
    """The text of a small, ordinary file with a single name; None for anything else."""
    try:
        facts = os.stat(path, follow_symlinks=False)
        if facts.st_size > READ_MAX or facts.st_nlink > 1 or not os.path.isfile(path) or os.path.islink(path):
            return None
        with open(path, "rb") as handle:
            data = handle.read(READ_MAX + 1)
    except OSError:
        return None
    if len(data) > READ_MAX:
        return None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\x00" in data:
        return None
    for encoding in ("utf-8-sig", "cp874"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _walk(root: str) -> tuple[list[tuple[str, str, bool]], bool]:
    """((relative name, real path, only its name is looked at) of every file), whether some were left out."""
    found: list[tuple[str, str, bool]] = []
    cut = False
    by_name: set[str] = set()

    def failed(_: OSError) -> None:
        nonlocal cut
        cut = True

    for folder, folders, names in os.walk(root, followlinks=False, onerror=failed):
        depth = len(Path(os.path.relpath(folder, root)).parts) if folder != root else 0
        only_names = folder in by_name
        kept = []
        for name in sorted(folders):
            full = os.path.join(folder, name)
            # a junction or link may lead anywhere: only what really lies here is read
            inside = os.path.normcase(os.path.realpath(full)) == os.path.normcase(os.path.abspath(full))
            if name.lower() in SKIP or not inside:
                continue
            if depth >= DEPTH_MAX:
                cut = True
                continue
            kept.append(name)
            if only_names or name.lower() in NAMES_ONLY:
                by_name.add(full)
        folders[:] = kept
        for name in sorted(names):
            if len(found) >= WALK_MAX:
                return found, True
            full = os.path.join(folder, name)
            found.append((os.path.relpath(full, root).replace(os.sep, "/"), full, only_names))
    return found, cut


def look(folders: list[dict]) -> tuple[list[dict], list[dict], dict, bool]:
    """(confirmed findings, files that may be sent, files per folder, whether anything was missed).

    A file to send is {"folder", "path", "text", "masked", "lines", "cut"}; its text is already
    masked and its lines numbered."""
    found: list[dict] = []
    wanted: list[tuple[int, str, dict]] = []
    counts: dict[int, int] = {}
    missed = False
    until, read = time.monotonic() + LOOK_SEC, 0

    def finding(code: str, severity: str, where: str) -> None:
        nonlocal missed
        if len(found) < FOUND_MAX:
            found.append({"code": code, "severity": severity, "where": where[-160:]})
        else:
            missed = True

    for row in folders:
        if not os.path.isdir(row["path"]) or os.path.normcase(os.path.realpath(row["path"])) != os.path.normcase(row["path"]):
            missed = True                        # gone, or now leads somewhere else
            continue
        files, cut = _walk(row["path"])
        missed |= cut
        counts[row["id"]] = len(files)
        for relative, full, only_name in files:
            name = relative.rsplit("/", 1)[-1].lower()
            ext = os.path.splitext(name)[1] or (name if name == ".env" else "")
            where = f"{row['name']}/{relative}"
            if ext in KEYS or (name.startswith(KEY_NAMES) and ext != ".pub"):
                finding("code_key", "high", where)
                continue
            if ext in DATA_COPIES:
                finding("db_copy", "medium", where)
                continue
            settings = ext in SETTINGS or name.startswith(".env")
            if only_name or (not settings and ext not in CODE):
                continue
            if ext == ".sql" and _is_dump(full):
                finding("db_copy", "medium", where)
                continue
            if read >= BYTES_MAX or time.monotonic() > until:
                missed = True
                continue
            text = _read(full)
            if text is None:
                missed = True
                continue
            read += len(text)
            lines = text.replace("\r\n", "\n").split("\n")
            if _PEM.search(text):
                finding("code_key", "high", where)
                continue
            reported = False
            for number, line in enumerate(lines, 1):
                if len(line) > LINE_MAX:
                    missed = True
                if not reported and _secrets(line[:LINE_MAX], settings):
                    reported = True
                    finding("config_secret" if settings else "code_secret", "medium" if settings else "high",
                            f"{where}:{number}")
            # settings and files named for secrets are never sent
            if settings or any(guard.secret_name(part) for part in relative.split("/")):
                continue
            score = (2 if _NAMES.search(relative) else 0) + min(len(_RISKY.findall(text[:60_000])), 8)
            if score:
                masked, hidden, size, numbered = [], 0, 0, 0
                for number, (safe, n) in enumerate(mask_lines(lines[:2000]), 1):
                    safe = safe[:600]
                    if size + len(safe) > SEND_PER_FILE:
                        break
                    masked.append(f"{number}: {safe}")
                    hidden, size, numbered = hidden + n, size + len(safe) + 8, number
                wanted.append((-score, where, {"folder": row["id"], "path": where, "text": "\n".join(masked),
                                               "masked": hidden, "lines": numbered, "cut": numbered < len(lines) - 1}))
    chosen, total = [], 0
    for _, _, item in sorted(wanted, key=lambda w: w[:2]):
        if len(chosen) < SEND_FILES and total + len(item["text"]) <= SEND_TOTAL:
            chosen.append(item)
            total += len(item["text"])
    return found, chosen, counts, missed


def _is_dump(path: str) -> bool:
    try:
        if os.path.getsize(path) < 100 * 1024 or os.path.islink(path):
            return False
        with open(path, "rb") as handle:
            head = handle.read(256 * 1024)
    except OSError:
        return False
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        head = head[:len(head) // 2 * 2].decode("utf-16", "replace").encode("utf-8", "replace")
    return b"INSERT INTO" in head.upper() or b"INSERT [" in head.upper()


class CodeBook:
    """The folders the owner registered; *path* keeps them (None keeps them in memory)."""

    def __init__(self, path: Path | None, *, forbidden: list[tuple[str, str]]) -> None:
        self._path = path
        self._forbidden = forbidden
        self._lock = threading.Lock()
        self._rows: list[dict] | None = None
        self._next = 1

    def _all(self) -> list[dict]:
        if self._rows is None:
            rows: list = []
            if self._path is not None and self._path.exists():
                try:
                    value = json.loads(self._path.read_text(encoding="utf-8"))
                    value, self._next = value["rows"], int(value["next"])
                    rows = [r for r in value if isinstance(r, dict) and type(r.get("id")) is int
                            and isinstance(r.get("path"), str) and isinstance(r.get("name"), str)]
                except (OSError, ValueError, TypeError, KeyError):
                    log.warning("secscan: the code folder list cannot be read")
                    raise CodeError("list_unreadable", 500) from None
            self._rows = rows
        return self._rows

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staging = self._path.with_suffix(".tmp")
        staging.write_text(json.dumps({"next": self._next, "rows": self._rows}, ensure_ascii=False), encoding="utf-8")
        os.replace(staging, self._path)

    def listed(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._all()]

    def usable(self) -> tuple[list[dict], bool]:
        """(folders still allowed today, whether one was refused)."""
        good, refused = [], False
        for row in self.listed():
            try:
                guard.check_folder(row["path"], self._forbidden)
                good.append(row)
            except guard.FileDenied:
                refused = True
        return good, refused

    def add(self, name: object, path: object) -> dict:
        if not isinstance(name, str) or not name.strip() or any(ord(c) < 32 for c in name) or "/" in name:
            raise CodeError("bad_name")
        try:
            real = guard.check_folder(path, self._forbidden)
        except guard.FileDenied as exc:
            raise CodeError(exc.code, exc.status) from None
        with self._lock:
            rows = self._all()
            if len(rows) >= FOLDERS_MAX:
                raise CodeError("too_many_folders", 409)
            label = name.strip()[:NAME_MAX]
            if any(os.path.normcase(r["path"]) == os.path.normcase(real) or r["name"] == label for r in rows):
                raise CodeError("already_listed", 409)
            number = max([self._next, *(r["id"] + 1 for r in rows)])
            row = {"id": number, "name": label, "path": real, "files": None, "scanned": ""}
            self._next = number + 1
            rows.append(row)
            self._save()
            return dict(row)

    def remove(self, number: object) -> None:
        with self._lock:
            rows = self._all()
            keep = [r for r in rows if r["id"] != number]
            if len(keep) == len(rows):
                raise CodeError("no_such_folder", 404)
            self._rows = keep
            self._save()

    def scanned(self, counts: dict[int, int]) -> None:
        stamp = datetime.now(timezone.utc).isoformat()
        with self._lock:
            for row in self._all():
                if row["id"] in counts:
                    row["files"], row["scanned"] = counts[row["id"]], stamp
            try:
                self._save()
            except OSError as exc:
                log.warning("secscan: cannot keep the folder list: %s", type(exc).__name__)


def facts_of(found: list[dict]) -> list[dict]:
    return [{"scope": "code", "code": f["code"], "severity": f["severity"], "where": f["where"], "detail": "", "from_code": True}
            for f in found]


def payload(files: list[dict]) -> str:
    return "\n\n".join(f"=== FILE {f['path']}\n{f['text']}" for f in files)


def shown(files: list[dict], counts: dict[int, int]) -> dict[str, Any]:
    return {"total": sum(counts.values()),
            "files": [{"folder": f["folder"], "path": f["path"], "kb": max(1, len(f["text"].encode("utf-8")) // 1024),
                       "masked": f["masked"]} for f in files]}
