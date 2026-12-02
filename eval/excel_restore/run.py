"""Test putting back lost Excel formulas, against a real Excel.

    python -m eval.excel_restore.run --work <empty folder> [--only L1,M3] [--out results]

Steps: Excel authors three workbooks (low, medium, high complexity) and its own values are the
truth; Excel damages them the way a person does; the checker proposes formulas and writes new
files (as many rounds as it takes, like IT pressing the button again); Excel opens the new files,
recalculates, and every cell is compared with the truth.  Files that will not open are made at
byte level and checked by the checker and by Excel.

Two policies are scored.  "default" is what the page pre-ticks: formulas that the nearest
formula on each side agrees on (typed over, cleared).  "with edge" is IT also ticking the offers
that rest on one side only (a number next to a run of formulas).

Needs Excel on this computer (driven invisibly, macros off) and the built checker.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from eval.excel_restore import excel, models, scenarios
from floormon.sandbox import runner

ROUNDS_MAX = 6
DEFAULT_KINDS = {"typed", "empty"}
ALL_KINDS = {"typed", "empty", "edge"}


def close(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return (a in (None, "")) and (b in (None, "")) or a == b


def author(work: Path) -> dict:
    tasks = []
    (work / "orig").mkdir(parents=True, exist_ok=True)
    for name, build in models.MODELS.items():
        src = work / f"{name}.src.xlsx"
        manifest = build(src)
        tasks.append({"id": name, "kind": "author", "in": str(src), "out": str(work / "orig" / f"{name}.xlsx"), **manifest})
    results = excel.run(tasks, work / "w_author", timeout=600)
    bad = {k: v.get("error") for k, v in results.items() if not v["ok"]}
    if bad:
        raise SystemExit(f"Excel could not author the workbooks: {bad}")
    return {k: v["dump"] for k, v in results.items()}


def restore_rounds(data: bytes, kinds: set[str]):
    """Propose and apply (the offers of *kinds*) until nothing more is offered.  Returns the last file (None
    when nothing was applied), the first round's offers {(sheet, cell): (formula, kind)}, the first round's
    skipped {(sheet, cell): why}, the number of rounds, and notes."""
    first: dict = {}
    skipped: dict = {}
    notes: list[str] = []
    current, rounds = data, 0
    for n in range(ROUNDS_MAX):
        try:
            offer = runner.propose(current)
        except runner.CheckError as exc:
            notes.append(f"propose failed: {exc.code}")
            break
        pairs = [(s["part"], p["cell"]) for s in offer["sheets"] for p in s["proposals"] if p["kind"] in kinds]
        if n == 0:
            first = {(s["name"], p["cell"]): (p["formula"], p["kind"]) for s in offer["sheets"] for p in s["proposals"]}
            skipped = {(s["name"], k["cell"]): k["why"] for s in offer["sheets"] for k in s["skipped"]}
        if not pairs:
            break
        try:
            current, _ = runner.apply(current, pairs[:200])
        except runner.CheckError as exc:
            notes.append(f"apply failed: {exc.code}")
            break
        rounds += 1
    return (current if rounds else None), first, skipped, rounds, notes


def score(case, tr: dict, first: dict, skipped: dict, dump, rounds: int, kinds: set[str]) -> dict:
    names = set(case.damaged)
    applied = {k for k, (_, kind) in first.items() if kind in kinds}
    ok = wrong = missed = unknown = 0
    wrong_cells = []
    for key in sorted(names):
        want = tr[key[0]][key[1]]
        cell = (dump.get(key[0]) or {}).get(key[1]) if dump is not None else None
        right = bool(cell and cell["f"] and cell["r"] == want["r"] and close(cell["v"], want["v"]))
        if right:
            ok += 1                                        # restored, in this round or a later one
        elif key in applied and dump is None:
            unknown += 1
        elif key in applied or (cell and cell["f"]):
            wrong += 1
            wrong_cells.append(f"{key[1]}: {None if not cell else cell['r']} (wanted {want['r']})")
        else:
            missed += 1
    offered_other = sorted(f"{s}!{a}" for (s, a), (_, kind) in first.items() if (s, a) not in names and kind in kinds)
    changed = []
    if dump is not None:
        skip_cells = names | {tuple(x.split("!", 1)) for x in offered_other}
        for sheet, cells in tr.items():
            for addr, want in cells.items():
                if (sheet, addr) in skip_cells:
                    continue
                cell = (dump.get(sheet) or {}).get(addr)
                same = (cell is not None and cell["f"] == want["f"] and (not want["f"] or cell["r"] == want["r"])
                        and close(cell["v"], want["v"]))
                if not same:
                    changed.append(f"{sheet}!{addr}")
    return {"restored_ok": ok, "wrong": wrong, "missed": missed, "unknown": unknown, "rounds": rounds,
            "offered_other": len(offered_other), "offered_other_cells": offered_other[:6],
            "changed_other": len(changed), "changed_cells": changed[:6], "wrong_cells": wrong_cells[:5]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--only", default="")
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("results"))
    args = parser.parse_args()
    if runner.program() is None:
        raise SystemExit("the checker is not built: cargo build --release in native/filecheck")
    work: Path = args.work
    started = time.time()
    truth = author(work)
    only = {x for x in args.only.split(",") if x}

    cases = [c for c in scenarios.damage_cases(truth) if not only or c.id in only]
    (work / "damaged").mkdir(exist_ok=True)
    tasks = [{"id": c.id, "kind": "damage", "in": str(work / "orig" / f"{c.model}.xlsx"),
              "out": str(work / "damaged" / f"{c.id}.xlsx"), "actions": c.actions} for c in cases]
    do_corrupt = not only or "corrupt" in only
    password_case = do_corrupt
    if password_case:
        tasks.append({"id": "P1", "kind": "damage", "in": str(work / "orig" / "medium.xlsx"),
                      "out": str(work / "damaged" / "P1.xlsx"), "actions": [], "password": "test-only-1"})
    made = excel.run(tasks, work / "w_damage", timeout=900)

    # ── the checker's side ──
    runs: dict[str, dict] = {}
    dump_tasks = []
    (work / "restored").mkdir(exist_ok=True)
    for c in cases:
        if not made[c.id]["ok"]:
            runs[c.id] = {"error": made[c.id].get("error")}
            continue
        data = (work / "damaged" / f"{c.id}.xlsx").read_bytes()
        t0 = time.time()
        row = {}
        for label, kinds in (("default", DEFAULT_KINDS), ("edge", ALL_KINDS)):
            if label == "edge" and not any(kind == "edge" for _, kind in row["default"]["first"].values()):
                continue
            final, first, skipped, rounds, notes = restore_rounds(data, kinds)
            row[label] = {"first": first, "skipped": skipped, "rounds": rounds, "notes": notes}
            if final is not None:
                path = work / "restored" / f"{c.id}.{label}.xlsx"
                path.write_bytes(final)
                dump_tasks.append({"id": f"{c.id}.{label}", "kind": "dump", "path": str(path)})
        row["seconds"] = round(time.time() - t0, 2)
        runs[c.id] = row

    # ── files that will not open ──
    corrupt_rows, corrupt_tasks = [], []
    base = (work / "orig" / "medium.xlsx").read_bytes()
    (work / "corrupt").mkdir(exist_ok=True)

    def diagnose(cid: str, what: str, data: bytes, name: str, path: Path) -> None:
        try:
            report = runner.check(data, name)
            codes = sorted({f["code"] for f in report["findings"] if f["severity"] in ("bad", "warn")})
            bad = sorted({f["code"] for f in report["findings"] if f["severity"] == "bad"})
            kept, total = len(report["recoverable"]), report["parts_total"]
        except runner.CheckError as exc:
            codes, bad, kept, total = [f"check failed: {exc.code}"], [], 0, 0
        corrupt_rows.append({"id": cid, "what": what, "codes": codes, "bad": bad, "kept": kept, "total": total})
        corrupt_tasks.append({"id": "c_" + cid, "kind": "dump", "path": str(path)})
        # Then the rescue: a new file from the parts that still read, which Excel is asked to open.
        try:
            fixed, said = runner.rescue(data)
            fixed_path = path.with_name(path.stem + ".rescued.xlsx")
            fixed_path.write_bytes(fixed)
            corrupt_rows[-1]["rescue"] = {"ok": True, "kept": said["kept"], "lost": said["lost_count"],
                                          "resummed": said["resummed_count"]}
            corrupt_tasks.append({"id": "r_" + cid, "kind": "dump", "path": str(fixed_path)})
        except runner.CheckError as exc:
            corrupt_rows[-1]["rescue"] = {"ok": False, "why": exc.code}

    if do_corrupt:
        for cid, what, data, name in scenarios.corruptions(base):
            path = work / "corrupt" / f"{cid}.xlsx"
            path.write_bytes(data)
            diagnose(cid, what, data, name, path)
        if made.get("P1", {}).get("ok"):
            path = work / "damaged" / "P1.xlsx"
            diagnose("P1", "saved with a password", path.read_bytes(), "a.xlsx", path)

    opened = excel.run(dump_tasks + corrupt_tasks, work / "w_dump", timeout=900) if (dump_tasks or corrupt_tasks) else {}

    # ── scoring ──
    rows = []
    for c in cases:
        run = runs[c.id]
        if "error" in run:
            rows.append({"id": c.id, "model": c.model, "what": c.what, "error": run["error"]})
            continue
        tr = truth[c.model]
        out = {"id": c.id, "model": c.model, "what": c.what, "expect": c.expect, "damaged": len(c.damaged),
               "seconds": run["seconds"]}
        for label, kinds in (("default", DEFAULT_KINDS), ("edge", ALL_KINDS)):
            if label not in run:
                continue
            part = run[label]
            dump = (opened.get(f"{c.id}.{label}") or {}).get("dump")
            kinds_of_first = {kind for _, kind in part["first"].values()}
            result = score(c, tr, part["first"], part["skipped"], dump, part["rounds"], kinds)
            result["detected"] = sum(1 for k in c.damaged if k in part["first"] or k in part["skipped"])
            result["offered"] = sum(1 for k in c.damaged if k in part["first"])
            result["kinds"] = sorted(kinds_of_first)
            result["notes"] = part["notes"]
            out[label] = result
        rows.append(out)

    truth_formulas = {m: sum(1 for cells in tr.values() for c in cells.values() if c["f"]) for m, tr in truth.items()}
    corrupt_report = []
    for r in corrupt_rows:
        d = opened.get("c_" + r["id"], {})
        survived = sum(1 for cells in d["dump"].values() for c in cells.values() if c["f"]) if d.get("ok") else None
        r.update(excel_opens=bool(d.get("ok")), excel_error=(d.get("error") or "")[:120],
                 formulas_after_excel=survived, formulas_before=truth_formulas["medium"])
        if r.get("rescue", {}).get("ok"):
            after = opened.get("r_" + r["id"], {})
            r["rescue"]["excel_opens"] = bool(after.get("ok"))
            if after.get("ok"):
                r["rescue"]["formulas"] = sum(1 for cells in after["dump"].values() for c in cells.values() if c["f"])
        corrupt_report.append(r)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(
        {"cases": rows, "corruptions": corrupt_report, "seconds": round(time.time() - started)},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"cases": len(rows), "seconds": round(time.time() - started)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
