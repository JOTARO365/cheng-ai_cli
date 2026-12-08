"""Code size per module, number of third-party imports, and functions longer than LIMIT lines (T-67 item e).
Run:  .venv/Scripts/python.exe scripts/bench/code_report.py [--json]
Counts lines of the git-tracked .py files under floormon/ and engine/ etc.; a function's length is end_lineno - lineno + 1 (comments and blanks included)."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

LIMIT = 40
ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    files = [f for f in subprocess.check_output(["git", "ls-files", "*.py"], cwd=ROOT, text=True).split() if not f.startswith(("tests/", "vendor/"))]
    stdlib = set(sys.stdlib_module_names)
    first_party = {p.name for p in ROOT.iterdir() if p.is_dir()}
    lines: dict[str, int] = defaultdict(int)
    third: set[str] = set()
    long_funcs: list[tuple[int, str]] = []
    for f in files:
        text = (ROOT / f).read_text(encoding="utf-8", errors="replace")
        parts = f.split("/")
        lines["/".join(parts[:2]) if len(parts) > 2 else parts[0]] += text.count("\n") + 1
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            else:
                names = []
            third.update(n for n in names if n not in stdlib and n not in first_party)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (node.end_lineno or 0) - node.lineno + 1 > LIMIT:
                long_funcs.append(((node.end_lineno or 0) - node.lineno + 1, f"{f}:{node.lineno} {node.name}"))
    report = {"files": len(files), "lines_total": sum(lines.values()), "lines_by_module": dict(sorted(lines.items(), key=lambda kv: -kv[1])),
              "third_party_imports": sorted(third), "functions_over_limit": len(long_funcs), "limit": LIMIT, "longest": sorted(long_funcs, reverse=True)[:15]}
    if "--json" in sys.argv:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(f"files {report['files']} · lines {report['lines_total']} · third-party imports {len(third)} · functions over {LIMIT} lines: {len(long_funcs)}")
        for name, n in list(report["lines_by_module"].items())[:15]:
            print(f"{n:7d}  {name}")
        print("third party:", ", ".join(report["third_party_imports"]))
        for n, name in report["longest"]:
            print(f"{n:5d}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
