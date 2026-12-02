"""Hand one untrusted file to the checker program and read back its report.

The server never parses the file: it passes the bytes to ``filecheck`` (Rust,
native/filecheck) on standard input.  The program
  * lowers itself to Windows "low" integrity before reading (it cannot write the
    user's files);
  * gets an empty environment and an empty temporary folder;
  * on Windows is put in a job: limited memory and processor time, may not start
    another process, and is killed with the job;
  * has a time limit, and its answer is checked field by field and cut to size.
Not covered, and said so in docs/FILE_DOCTOR.md: it is the same Windows account,
so it could still read that account's files and use the network if it were taken
over.  It contains no code that does either.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SIZE_MAX = 20 * 1024 * 1024
TIMEOUT_SEC = 20.0
MEMORY_MAX = 384 * 1024 * 1024
CPU_SEC = 15
REPORT_MAX = 256 * 1024
TEXT_MAX = 160
LIST_MAX = 60
SEVERITIES = ("bad", "warn", "info")
RESTORE_SIZE_MAX = 10 * 1024 * 1024       # an xlsx to put formulas back into
RESTORE_OUT_MAX = 64 * 1024 * 1024
PROPOSALS_MAX = 200
_CELL = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
_PART = re.compile(r"^xl/worksheets/[A-Za-z0-9_.-]{1,60}\.xml$")
_WHY = ("not_plain", "neighbours_differ", "not_supported")
_KIND = ("typed", "empty", "edge")


class CheckError(Exception):
    def __init__(self, code: str, status: int = 502) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def program() -> Path | None:
    """The built checker, or None."""
    name = "filecheck.exe" if os.name == "nt" else "filecheck"
    built = Path(__file__).resolve().parents[2] / "native" / "filecheck" / "target" / "release" / name
    return built if built.is_file() else None


def _job():
    """A Windows job that limits whatever is put in it.  Returns (assign, close)."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Counters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Counters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise CheckError("cannot_limit", 500)
    limits = Extended()
    basic = limits.BasicLimitInformation
    # process time | active processes | process memory | die on unhandled error | kill on close
    basic.LimitFlags = 0x2 | 0x8 | 0x100 | 0x400 | 0x2000
    basic.PerProcessUserTimeLimit = CPU_SEC * 10_000_000
    basic.ActiveProcessLimit = 1
    limits.ProcessMemoryLimit = MEMORY_MAX
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel.CloseHandle(handle)
        raise CheckError("cannot_limit", 500)

    def assign(process: subprocess.Popen) -> None:
        if not kernel.AssignProcessToJobObject(handle, int(process._handle)):
            raise CheckError("cannot_limit", 500)

    return assign, lambda: kernel.CloseHandle(handle)


def _text(value: object) -> str:
    return value[:TEXT_MAX] if isinstance(value, str) else ""


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value < 10**12 else 0


def checked(raw: bytes) -> dict:
    """The report, holding only what is expected."""
    try:
        data = json.loads(raw.decode("utf-8"))
        if data["v"] != 1 or not isinstance(data["findings"], list):
            raise ValueError("shape")
        findings = [{"severity": f["severity"], "code": _text(f["code"]), "part": _text(f["part"]),
                     "count": _count(f["count"])}
                    for f in data["findings"][:LIST_MAX] if f["severity"] in SEVERITIES]
        return {"kind": _text(data["kind"]), "size": _count(data["size"]), "findings": findings,
                "more": _count(data["more"]), "parts_total": _count(data["parts_total"]),
                "parts_whole": _count(data["parts_whole"]),
                "recoverable": [_text(n) for n in data["recoverable"][:LIST_MAX]]}
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):
        raise CheckError("bad_report") from None


def _run(args: list[str], data: bytes, *, executable: Path | None, timeout: float, out_max: int) -> bytes:
    """Start the checker with *args*, give it *data* on standard input, return what it wrote."""
    executable = executable or program()
    if executable is None:
        raise CheckError("not_built", 503)
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    assign, close = _job() if sys.platform == "win32" else (lambda process: None, lambda: None)
    try:
        with tempfile.TemporaryDirectory(prefix="fm-filecheck-") as empty:
            try:
                process = subprocess.Popen(
                    [str(executable), *args], cwd=empty, env=keep, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError:
                raise CheckError("cannot_start") from None
            try:
                # The program reads everything before it works, so the limits are in
                # place before it sees a byte of the file.
                assign(process)
                out, _ = process.communicate(data, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise CheckError("timeout", 504) from None
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
    finally:
        close()
    if process.returncode != 0 or len(out) > out_max:
        raise CheckError("checker_failed")
    return out


def check(data: bytes, name: str, *, executable: Path | None = None,
          timeout: float = TIMEOUT_SEC) -> dict:
    """Check the bytes of a file called *name*.  Blocking."""
    if len(data) > SIZE_MAX:
        raise CheckError("file_too_large", 413)
    extension = os.path.splitext(str(name))[1].lstrip(".").lower()
    if not (extension.isascii() and extension.isalnum() and len(extension) <= 8):
        extension = ""
    return checked(_run([extension], data, executable=executable, timeout=timeout, out_max=REPORT_MAX))


def _cell(value: object) -> str:
    return value if isinstance(value, str) and _CELL.match(value) else ""


def proposals_checked(raw: bytes) -> dict:
    """The formulas the checker offers, holding only what is expected."""
    try:
        data = json.loads(raw.decode("utf-8"))
        if data["v"] != 1 or not isinstance(data["sheets"], list):
            raise ValueError("shape")
        sheets = []
        for sheet in data["sheets"][:64]:
            part = sheet["part"]
            if not isinstance(part, str) or not _PART.match(part):
                continue
            found = [{"cell": _cell(p["cell"]), "formula": _text(p["formula"]), "value": _text(p["value"])[:40],
                      "kind": p["kind"] if p["kind"] in _KIND else ""}
                     for p in sheet["proposals"][:PROPOSALS_MAX]]
            skipped = [{"cell": _cell(s["cell"]), "why": s["why"]} for s in sheet["skipped"][:PROPOSALS_MAX]
                       if s["why"] in _WHY]
            sheets.append({"part": part, "name": _text(sheet["name"])[:120],
                           "proposals": [p for p in found if p["cell"] and p["formula"] and p["kind"]],
                           "skipped": [s for s in skipped if s["cell"]]})
        return {"sheets": sheets, "proposed": sum(len(s["proposals"]) for s in sheets),
                "readable": data.get("error") != "not_readable"}
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError, AttributeError):
        raise CheckError("bad_report") from None


def propose(data: bytes, *, executable: Path | None = None, timeout: float = TIMEOUT_SEC) -> dict:
    """Formulas that look typed over in an xlsx, with the formula that fits each.  Blocking."""
    if len(data) > RESTORE_SIZE_MAX:
        raise CheckError("file_too_large", 413)
    return proposals_checked(_run(["propose"], data, executable=executable, timeout=timeout,
                                  out_max=REPORT_MAX))


def apply(data: bytes, cells: list[tuple[str, str]], *, executable: Path | None = None,
          timeout: float = 30.0) -> tuple[bytes, int]:
    """A new xlsx with the formula put back in each of *cells* ((part, cell) pairs).  The
    checker works every formula out again; a cell it no longer offers refuses the lot."""
    if len(data) > RESTORE_SIZE_MAX:
        raise CheckError("file_too_large", 413)
    if not cells or len(cells) > PROPOSALS_MAX:
        raise CheckError("nothing_chosen", 400)
    if not all(_PART.match(part) and _CELL.match(cell) for part, cell in cells):
        raise CheckError("bad_request", 400)
    instructions = " ".join(f"{part}!{cell}" for part, cell in cells).encode("ascii") + b"\n"
    out = _run(["apply"], instructions + data, executable=executable, timeout=timeout,
               out_max=RESTORE_OUT_MAX + 4096)
    head, _, body = out.partition(b"\n")
    try:
        answer = json.loads(head.decode("utf-8"))
        ok, changed = answer["ok"] is True, answer.get("changed", 0)
        if not ok:
            why = answer.get("why")
            raise CheckError(why if why in ("stale", "nothing_chosen", "not_readable", "not_supported",
                                            "too_large", "self_check", "bad_request") else "checker_failed",
                             409 if why == "stale" else 422)
        if type(changed) is not int or changed != len(cells) or answer.get("size") != len(body):
            raise ValueError("shape")
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise CheckError("bad_report") from None
    return body, changed


_LOST_NAME = re.compile(r"^[A-Za-z0-9_./\[\] -]{1,120}$")


def rescue(data: bytes, *, executable: Path | None = None, timeout: float = 30.0) -> tuple[bytes, dict]:
    """A new zip-based file (xlsx, docx, pptx) made of the parts of a damaged one that still
    read, with a fresh table of contents and checksums.  Returns (file, what was kept and lost).
    Parts that cannot be unpacked are left out, never invented.  Blocking."""
    if len(data) > RESTORE_SIZE_MAX:
        raise CheckError("file_too_large", 413)
    out = _run(["rescue"], data, executable=executable, timeout=timeout, out_max=RESTORE_OUT_MAX + 4096)
    head, _, body = out.partition(b"\n")
    try:
        answer = json.loads(head.decode("utf-8"))
        if answer["v"] != 1:
            raise ValueError("shape")
        if answer["ok"] is not True:
            why = answer.get("why")
            raise CheckError(why if why in ("nothing_found", "nothing_wrong", "too_large", "self_check")
                             else "checker_failed", 422)
        counts = [answer["kept"], answer["lost_count"], answer["resummed_count"]]
        if any(type(n) is not int or n < 0 for n in counts) or answer.get("size") != len(body):
            raise ValueError("shape")
        names = lambda key: [n for n in answer[key][:40] if isinstance(n, str) and _LOST_NAME.match(n)]  # noqa: E731
        return body, {"kept": counts[0], "lost_count": counts[1], "resummed_count": counts[2],
                      "lost": names("lost"), "resummed": names("resummed"),
                      "directory_was_whole": answer["directory_was_whole"] is True}
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, AttributeError):
        raise CheckError("bad_report") from None
