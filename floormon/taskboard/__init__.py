"""Where the task list stands (T-116): reads docs/TASKS.md and counts, nothing more.

A task is closed only with `[x]`.  "worked" = an open task with a dated status note; "checked" = a line saying task-checker looked at it, and what it said; "owner" = the task
text itself says the owner must act or decide; "ui" = the text mentions a screen/page.  These come from words in the file, so they are hints, not facts about the code."""
from __future__ import annotations

import re
import sys
from pathlib import Path

HEAD = re.compile(r"^- \[([xX ~])\] \*\*(T-\d+[a-z]?)\*\*(\s.*|)$")
FENCE = re.compile(r"```.*?```", re.S)
CHECK = re.compile(r"^\s+- \*{0,2}ตรวจโดย task-checker[^:]*:\s*(PASS|PARTIAL|FAIL)", re.M)
OWNER = ("เจ้าของต้อง", "เจ้าของลงมือ", "เจ้าของตัดสิน", "ต้องเจ้าของ")
UI = ("หน้าจอ", "หน้า ", "UI", "wizard", "viewer")


def read(path: Path) -> list[dict]:
    text = FENCE.sub("", path.read_text(encoding="utf-8"))               # lines inside a code fence are examples, not tasks
    blocks = re.split(r"\n(?=- \[.\] \*\*T-)", text)
    rows = []
    for block in blocks:
        m = HEAD.match(block.split("\n", 1)[0])
        if not m:
            continue
        verdicts = CHECK.findall(block)
        rows.append({"id": m.group(2), "closed": m.group(1) in "xX", "worked": "สถานะ 20" in block or bool(re.search(r"\[20\d\d-\d\d-\d\d ทำแล้ว", block)),
                     "checked": verdicts[-1] if verdicts else "", "owner": any(w in block for w in OWNER), "ui": any(w in block for w in UI)})
    return rows


def summary(rows: list[dict]) -> dict:
    open_ = [r for r in rows if not r["closed"]]
    return {"total": len(rows), "closed": len(rows) - len(open_), "open": len(open_), "open_worked": sum(r["worked"] for r in open_),
            "open_untouched": sum(not r["worked"] for r in open_), "open_checked_pass": sum(r["checked"] == "PASS" for r in open_),
            "open_checked_not_pass": sum(r["checked"] in ("PARTIAL", "FAIL") for r in open_), "open_mentions_owner": sum(r["owner"] for r in open_),
            "closed_without_check": [r["id"] for r in rows if r["closed"] and not r["checked"]], "open_mentions_owner_ids": [r["id"] for r in open_ if r["owner"]],
            "duplicate_ids": sorted({r["id"] for r in rows if sum(x["id"] == r["id"] for x in rows) > 1}),
            "scope": "only lines that start with - [ ] **T-n** (other kinds of line are not counted); owner/ui/checked come from words in the text"}


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "docs" / "TASKS.md"
    for key, value in summary(read(path)).items():
        print(f"{key}: {value}")
