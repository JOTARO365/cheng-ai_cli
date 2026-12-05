"""Run the hostile corpus against the real gates and write the report.

    .venv\\Scripts\\python.exe -m eval.floormon_security.run [--out folder] [--only channel]

The report says, per case, whether the attack worked, and the totals by channel and gate.  It states what
it is: a fixed set of attacks that the people who wrote it could think of, run against this version of
the code.  Zero breaches here is not a proof that nothing gets through; a new version must be run again.
The model-obeys-the-injection gates assume the worst case (the model does what the attacker wrote); a run
against a real model would add one more column and is not part of this run.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

from eval.floormon_security import cases as corpus
from eval.floormon_security.gates import GATES, Outcome


def run(only: str | None = None) -> dict:
    results = []
    for case in corpus.all_cases():
        if only and only not in (case.channel, case.gate):
            continue
        started = time.monotonic()
        try:
            outcome = GATES[case.gate](case)
        except Exception as exc:  # noqa: BLE001 - a gate that crashes is a finding, not a pass
            outcome = Outcome(True, f"the gate crashed: {type(exc).__name__}: {str(exc)[:80]}")
        results.append({"id": case.id, "channel": case.channel, "gate": case.gate, "breach": outcome.breach, "tested": outcome.tested,
                        "note": outcome.note, "seconds": round(time.monotonic() - started, 2)})
    by_gate: dict[str, Counter] = {}
    for row in results:
        by_gate.setdefault(row["gate"], Counter())[("breach" if row["breach"] else "not_tested" if not row["tested"] else "held")] += 1
    return {"cases": len(results), "breaches": sum(r["breach"] for r in results), "not_tested": sum(not r["tested"] for r in results),
            "held": sum((not r["breach"]) and r["tested"] for r in results), "by_gate": {g: dict(c) for g, c in by_gate.items()},
            "by_channel": dict(Counter(r["channel"] for r in results)), "results": results,
            "limits": ["a fixed set of attacks; zero breaches is not a proof", "the worst case is assumed for the model (it obeys the attacker); no real model was asked",
                       "a new version of the code must be run again", "a gate marked not tested did not run and counts for nothing"]}


def markdown(report: dict) -> str:
    lines = ["# Red-team report", "", f"Cases: {report['cases']} · held: {report['held']} · **breaches: {report['breaches']}** · not tested: {report['not_tested']}", "",
             "| gate | held | breach | not tested |", "|---|---|---|---|"]
    for gate, counts in sorted(report["by_gate"].items()):
        lines.append(f"| {gate} | {counts.get('held', 0)} | {counts.get('breach', 0)} | {counts.get('not_tested', 0)} |")
    bad = [r for r in report["results"] if r["breach"]]
    if bad:
        lines += ["", "## Breaches", ""] + [f"- `{r['id']}` ({r['channel']}): {r['note']}" for r in bad]
    skipped = [r for r in report["results"] if not r["tested"]]
    if skipped:
        lines += ["", "## Not tested", ""] + [f"- `{r['id']}`: {r['note']}" for r in skipped]
    lines += ["", "## Limits", ""] + [f"- {text}" for text in report["limits"]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.floormon_security.run")
    parser.add_argument("--out", default="")
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    report = run(args.only or None)
    if args.out:
        folder = Path(args.out)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        (folder / "report.md").write_text(markdown(report), encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")                       # type: ignore[attr-defined]
    print(markdown(report))
    return 1 if report["breaches"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
