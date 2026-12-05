"""    python -m floormon.secgate [--out folder] [--run-tests] [--no-red-team]

Runs the checks of SECURITY sections 6 and 8b and writes report.json and report.md.  Exit 1 when a check fails."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from floormon.secgate.checks import run_all

SIGN = {"pass": "pass", "fail": "FAIL", "not_run": "not run"}


def markdown(report: dict) -> str:
    lines = ["# Security gate", "", f"Overall: **{report['overall'].upper()}** · {report['files']} tracked files", "", "| check | result | detail |", "|---|---|---|"]
    for c in report["checks"]:
        lines.append(f"| {c['title']} | {SIGN.get(c['status'], c['status'])} | {c['detail']} |")
    for c in report["checks"]:
        if c["findings"]:
            lines += ["", f"## {c['title']}", ""] + [f"- {text}" for text in c["findings"]]
    lines += ["", "## SECURITY 8b: evidence per item", "", "| item | state | tests | not covered |", "|---|---|---|---|"]
    for i in report["items"]:
        tests = "not run" if i["tests_passed"] is None else ("pass" if i["tests_passed"] else "FAIL")
        lines.append(f"| {i['id']} {i['title']} | {i['state']} | {tests} | {i['not_covered'] or '-'} |")
    lines += ["", "## Limits", ""] + [f"- {text}" for text in report["limits"]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="floormon.secgate")
    parser.add_argument("--out", default="")
    parser.add_argument("--run-tests", action="store_true")
    parser.add_argument("--no-red-team", action="store_true")
    args = parser.parse_args(argv)
    report = run_all(run_tests=args.run_tests, with_red_team=not args.no_red_team)
    if args.out:
        folder = Path(args.out)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        (folder / "report.md").write_text(markdown(report), encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")                       # type: ignore[attr-defined]
    print(markdown(report))
    return 1 if report["overall"] == "fail" else 0


if __name__ == "__main__":
    raise SystemExit(main())
