"""What a later look at a ticket knows: the earlier rounds and what computers printed.

Every look is a new call to the AI.  Nothing is remembered by the provider; this
text is built from what the system keeps, so any provider can take any round.
Output printed by a computer is the least trusted thing here: it is cut, cleaned
and boxed, and the answer it leads to is bounded like any other
(floormon.work.triage).
"""
from __future__ import annotations

import re

from floormon.work.triage import clean, redact

ROUNDS_MAX = 3                 # looks per ticket; after that a person carries on
NOTE_MAX = 600                 # what IT adds for a round
STEPS_SENT = 4
JOBS_SENT = 5
OUTPUT_SENT = 1500             # of one computer's output

_MAC = re.compile(r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f])")
_PROFILE_PATH = re.compile(r"(?i)\b([a-z]:\\users\\)[^\\\r\n]+?(?=\\|\s{2}|[\r\n\"']|$)", re.MULTILINE)
_NAMED_LINE = re.compile(r"(?im)^(\s*(?:computer|user ?name|user|host ?name)\s*:).*$")


def output_text(output: object, hide: list[str]) -> str:
    """A computer's output without its name, its users' folders or hardware addresses."""
    text = output if isinstance(output, str) else ""
    text = _NAMED_LINE.sub(r"\1 [hidden]", text.replace("\r\n", "\n"))
    text = _PROFILE_PATH.sub(r"\1[user]", text)
    for name in sorted((n for n in hide if len(n) >= 3), key=len, reverse=True):
        text = re.sub(re.escape(name), "[computer]", text, flags=re.IGNORECASE)
    return redact(_MAC.sub("[mac]", text), OUTPUT_SENT, lines=True)


def _decision(row: dict) -> str:
    return {"approved": "IT approved it", "rejected": "IT set it aside",
            "superseded": "replaced before anyone used it",
            "proposed": "not decided yet"}.get(row["status"], row["status"])


def _round(number: int, row: dict) -> str:
    body = row["body"]
    lines = []
    if body.get("note"):
        lines.append("IT noted before this round: " + redact(body["note"], NOTE_MAX))
    lines.append(f"Round {number}: {row['action'] or 'for a person'} ({_decision(row)})")
    lines.append("Summary: " + redact(body.get("summary"), 300))
    steps = [redact(s, 200) for s in (body.get("steps") or [])[:STEPS_SENT]]
    if steps:
        lines.append("Steps suggested: " + " / ".join(steps))
    if row["status"] == "approved" and row.get("reply"):
        lines.append("Message sent to the person: " + redact(row["reply"], 500))
    return "\n".join(lines)


def _job(job: dict) -> str:
    head = f"- {clean(job.get('runbook'), 40)}: {clean(job.get('status'), 20)}"
    if job.get("status") not in ("done", "failed"):
        return head
    head += f", exit code {job.get('exit_code')}"
    printed = output_text(job.get("output"), job.get("hide") or [])
    return head + ("\n  Printed by the computer:\n" + printed if printed else "")


def history_text(rounds: list[dict], jobs: list[dict]) -> str:
    """Everything done so far on the ticket, or "".  *rounds* and *jobs* oldest first."""
    parts = [_round(number, row) for number, row in enumerate(rounds, 1)]
    if jobs:
        parts.append("Work on a computer:\n" + "\n".join(_job(j) for j in jobs[-JOBS_SENT:]))
    return "<earlier_rounds>\n" + "\n\n".join(parts) + "\n</earlier_rounds>" if parts else ""


def note_text(note: object) -> str:
    text = redact(note, NOTE_MAX, lines=True)
    return f"<it_note>\n{text}\n</it_note>" if text else ""
