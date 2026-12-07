"""T-28 first round: are the generated work orders COMPLETE?  Run:  python -m eval.floormon_workorder.completeness

This says nothing about whether a person can follow them.  Whether a new IT person manages the work, how long it takes, how often they call for help and
which steps they report wrong can only come from real people doing real jobs: `trials.json` below is empty on purpose, and nothing here fills it."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from floormon.kb.starter import STARTERS
from floormon.workorder import WorkOrderError, from_guide, generate

ROOT = Path(__file__).resolve().parents[2]
FLOOR = json.loads((ROOT / "floormon" / "floors" / "office1.floor.json").read_text(encoding="utf-8"))
TRIALS = Path(__file__).with_name("trials.json")


def run() -> dict:
    made = refused = 0
    problems: list[str] = []
    risky_open = 0
    for n, guide in enumerate(STARTERS, 1):
        for dev in FLOOR["devices"]:
            case = {"id": f"lab-{n}-{dev['id']}", "title": guide.get("title", ""), "detail": "", "priority": "normal", "device_id": dev["id"]}
            for reviewed in (True, False):
                row = {"id": n, **guide, "status": "reviewed" if reviewed else "draft"}
                try:
                    wo = generate(case, FLOOR, playbook=from_guide(row))
                except WorkOrderError as err:
                    refused += 1
                    problems.append(f"guide {n} / {dev['id']}: {err.code}")
                    continue
                made += 1
                risky_open += sum(1 for s in wo["fix_steps"] if s["risky"] and not reviewed and not s.get("locked"))
    trials = json.loads(TRIALS.read_text(encoding="utf-8")) if TRIALS.is_file() else []
    return {"made": made, "refused": refused, "risky_step_not_locked": risky_open, "problems": problems[:10], "real_trials": len(trials),
            "claim": "none" if not trials else "see docs/MEASUREMENTS.md"}


if __name__ == "__main__":
    out = run()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    sys.exit(1 if out["risky_step_not_locked"] else 0)
