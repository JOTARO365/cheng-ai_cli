"""Pinning the head of the audit chain outside the database (T-36, SEC-7).

The chain in `fm_audit` shows that a row in the MIDDLE was changed.  It cannot show that the newest rows were cut off, or that the whole table was rewritten with a new,
consistent chain.  A pin is a short signed line (row id, that row's hash, time, number in the series) kept SOMEWHERE ELSE (another account's folder, a share, an e-mail), made now
and then.  The check later asks the database for each pinned row: if the row is gone, or its hash is different, the log was cut or rewritten after the pin was made.

Limits, on purpose: rows written after the last pin are covered only by the chain, not by a pin; whoever can write BOTH the database and the pin file (and has the key) can
make both agree, so the file must not live where the database administrator can write it; a deleted tail of the pin file is not noticed (only a hole in the middle is)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from typing import Callable, Protocol


class Source(Protocol):
    def audit_head(self) -> tuple[int, str] | None: ...
    def audit_hash_at(self, row_id: int) -> str | None: ...


def _mac(key: bytes, seq: int, row_id: int, row_hash: str, at: str, before: str) -> str:
    return hmac.new(key, f"{seq}|{row_id}|{row_hash}|{at}|{before}".encode(), hashlib.sha256).hexdigest()


def _lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(raw))
        except ValueError:
            out.append({"bad": raw[:80]})
    return out


def pin(source: Source, path: Path, key: bytes, *, sinks: tuple[Callable[[dict], None], ...] = (), clock: Callable[[], float] = time.time) -> dict | None:
    """Write one pin for the current head.  None when the table is empty or the head has not moved since the last pin."""
    if len(key) < 16:
        raise ValueError("key_too_short")
    head = source.audit_head()
    if head is None:
        return None
    rows = _lines(path)
    last = rows[-1] if rows and "mac" in rows[-1] else None
    if last and last["id"] == head[0] and last["row_hash"] == head[1]:
        return None
    seq, before = (last["seq"] + 1, last["mac"]) if last else (1, "")
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))
    record = {"seq": seq, "id": head[0], "row_hash": head[1], "at": at, "before": before, "mac": _mac(key, seq, head[0], head[1], at, before)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    for sink in sinks:
        try:
            sink(record)
        except Exception:  # noqa: BLE001 - a sink that fails (mail down) does not undo the pin
            pass
    return record


def check(source: Source, path: Path, key: bytes) -> dict:
    """{"ok": bool, "pins": n, "problems": [{"seq", "why"}]}.  Reasons: pin_file_edited, pin_missing_in_series, row_missing (cut off), row_changed (rewritten)."""
    problems: list[dict] = []
    rows = _lines(path)
    before, expect = "", 1
    for r in rows:
        if "mac" not in r:
            problems.append({"seq": 0, "why": "pin_file_edited"})
            continue
        good = all(k in r for k in ("seq", "id", "row_hash", "at", "before")) and hmac.compare_digest(str(r["mac"]), _mac(key, r["seq"], r["id"], r["row_hash"], r["at"], r["before"]))
        if not good:
            problems.append({"seq": r.get("seq", 0), "why": "pin_file_edited"})
            continue
        if r["seq"] != expect or r["before"] != before:
            problems.append({"seq": r["seq"], "why": "pin_missing_in_series"})
        before, expect = r["mac"], r["seq"] + 1
        actual = source.audit_hash_at(r["id"])
        if actual is None:
            problems.append({"seq": r["seq"], "why": "row_missing"})
        elif actual != r["row_hash"]:
            problems.append({"seq": r["seq"], "why": "row_changed"})
    return {"ok": not problems, "pins": len(rows), "problems": problems}
