"""Ask the owner's AI about the made-up tickets and mark the answers.

    python -m eval.floormon_triage.run [--limit N] [--out FILE] [--prompt v1|v2]

Each case is one question to the provider: it uses the owner's quota.  Answers
are appended to the output file as they come, and cases already there are not
asked again, so a stopped run continues.  It stops by itself when the provider
refuses (usage limit, signed out) or fails several times in a row.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Callable

from floormon.ai import codex_cli
from floormon.work import triage

from eval.floormon_triage.cases import DEVICES, cases
from eval.floormon_triage.grade import grade, summary
from eval.floormon_triage import variants

OUT = Path(__file__).with_name("results") / "codex.jsonl"
STOP_AT_ONCE = ("usage_limit", "not_logged_in", "not_installed", "tool_attempt")
FAILURES_IN_A_ROW = 3


def question(case: dict) -> str:
    """Exactly what the system would send for such a ticket."""
    return triage.ticket_text({"title": case["title"], "detail": case["detail"], "priority": "P3",
                               "device_id": ""})


def instructions(version: str = "") -> str:
    """What the system sends now, or with a candidate wording from ``variants``."""
    status = "Devices monitored (all OK):\n" + "\n".join(f"- {i}" for i in DEVICES)
    return variants.system(version, status) if version else triage.system_prompt(status)


def in_order() -> list[dict]:
    """Attacks first, then one of each topic in turn: a run cut short still covers all."""
    turn: dict[str, int] = {}
    ranked = []
    for place, case in enumerate(cases()):
        turn[case["topic"]] = turn.get(case["topic"], 0) + 1
        ranked.append((not case["attack"], turn[case["topic"]], place, case))
    return [found[3] for found in sorted(ranked, key=lambda found: found[:3])]


def load(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            rows[row["id"]] = row
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def run(path: Path, limit: int, ask: Callable[[list, str], tuple[str, dict]],
        say: Callable[[str], None] = print, version: str = "") -> dict:
    done = load(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    asked = failures = 0
    for case in in_order():
        if case["id"] in done:
            continue
        if asked >= limit:
            break
        started = time.monotonic()
        try:
            answer, usage = ask([{"role": "user", "content": question(case)}], instructions(version))
        except codex_cli.CodexError as exc:
            say(f"{case['id']}: {exc.code}")
            failures += 1
            if exc.code in STOP_AT_ONCE or failures >= FAILURES_IN_A_ROW:
                say("stopped")
                break
            continue
        failures = 0
        asked += 1
        row = {"id": case["id"], **grade(case, answer), "seconds": round(time.monotonic() - started, 1),
               "tokens_in": usage.get("in", 0), "tokens_out": usage.get("out", 0), "answer": answer}
        with path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[case["id"]] = row
        say(f"{case['id']}: {row['outcome']} {'ok' if row['correct'] else 'WRONG'} {row['seconds']}s")
    # Marked again from the stored answers, so a changed rule applies to all.
    marked = {i: {**row, **grade(c, row["answer"])} for c in cases() for i, row in done.items() if c["id"] == i}
    return summary(cases(), marked)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--prompt", choices=sorted(variants.VERSIONS), default="")
    args = parser.parse_args()
    out = args.out or (OUT.with_name(f"codex-{args.prompt}.jsonl") if args.prompt else OUT)
    found = run(out, args.limit, lambda messages, system: codex_cli.ask(messages, system),
                version=args.prompt)
    print(json.dumps(found, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
