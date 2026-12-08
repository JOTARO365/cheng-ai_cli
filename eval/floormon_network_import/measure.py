"""T-22 measurement on SYNTHETIC CSVs (made by this script, seeded).  What it measures: does the CSV importer return exactly the links that were written, with
formatting noise (case, spaces, delimiter, BOM, repeated rows, blank lines), and does it refuse (not silently fix) a wrong name or a loop.  It says nothing about
real diagrams or about reading images/PDFs.  Run:  python -m eval.floormon_network_import.measure"""
from __future__ import annotations

import json
import random

from floormon.floors.importer.network import from_csv


def topology(rng: random.Random, n: int) -> tuple[set[str], list[tuple[str, str]]]:
    ids = [f"dev-{i:02d}" for i in range(n)]
    links = [(ids[rng.randrange(0, i)], ids[i]) for i in range(1, n)]            # a tree: no loop
    return set(ids), links


def noisy(rng: random.Random, links: list[tuple[str, str]]) -> str:
    sep = rng.choice([",", ";", "\t"])
    head = rng.choice([("from", "to"), ("Source", "Target"), ("DEVICE", "UPLINK")])
    rows = [sep.join(head)]
    for a, b in links:
        rows.append(sep.join(rng.choice([str.lower, str.upper, lambda s: " " + s + " "])(x) for x in (a, b)))
        if rng.random() < 0.15:
            rows.append(rows[-1])
        if rng.random() < 0.1:
            rows.append("")
    return ("﻿" if rng.random() < 0.3 else "") + "\n".join(rows)


def run(trials: int = 300, seed: int = 7) -> dict:
    rng = random.Random(seed)
    exact = wrong_accept = refused_bad = bad = 0
    for _ in range(trials):
        ids, links = topology(rng, rng.randrange(3, 25))
        got = from_csv(noisy(rng, links), ids)
        exact += got["valid"] and {(l["from"], l["to"]) for l in got["links"]} == set(links) and len(got["links"]) == len(links)
        # one wrong name, or a loop closed on purpose: must be refused
        a, b = rng.choice(links)
        bad_links = [*links, ("dev-xx", b)] if rng.random() < 0.5 else [*links, (b, a)]
        verdict = from_csv(noisy(rng, bad_links), ids)
        bad += 1
        refused_bad += not verdict["valid"]
        wrong_accept += verdict["valid"]
    return {"trials": trials, "seed": seed, "exact_when_clean": exact, "bad_inputs": bad, "refused": refused_bad, "wrongly_accepted": wrong_accept,
            "scope": "synthetic CSV only; nothing about images, PDFs or real diagrams"}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
