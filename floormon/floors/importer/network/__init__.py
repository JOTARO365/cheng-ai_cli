"""Network diagram importer (T-22, on top of T-03b): a list of links in a CSV becomes a DRAFT `links` list for a person to check.

CSV only.  A diagram as an image or a PDF needs a vision model reading it, which is not wired here: `from_image` says so and does nothing.  (When it is wired, its
output must go through `check_links` like everything else, and a person must still confirm it: a model can read a diagram wrongly.)

Nothing is guessed: names are matched to device ids exactly (ignoring case and spaces at the ends); an unknown device, a link to itself, or a cycle is reported and
the draft is not valid.  Repeated rows give one link."""
from __future__ import annotations

import csv
import io
from typing import Any

from floormon.floors.validator import _validate_links

COLUMNS_FROM = ("from", "source", "src", "device", "uplink_from", "a")
COLUMNS_TO = ("to", "target", "dst", "uplink", "uplink_to", "b")
ROWS_MAX = 5000


class NotAvailable(Exception):
    pass


def _dialect(sample: str) -> csv.Dialect | type[csv.excel]:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def check_links(links: list[dict], device_ids: set[str]) -> list[str]:
    """The same checks the floor validator makes on `links` (unknown device, bad shape, cycle)."""
    adj: dict[str, list[str]] = {d: [] for d in device_ids}
    return _validate_links(links, device_ids, adj, "import")


def from_csv(text: object, device_ids: set[str]) -> dict[str, Any]:
    """Returns {"links": [...], "problems": [{"line", "why"}], "valid": bool}.  `valid` is True only when there are no problems and the validator accepts the links."""
    out: dict[str, Any] = {"links": [], "problems": [], "valid": False}
    if not isinstance(text, str) or not text.strip() or len(text) > 2_000_000:
        out["problems"].append({"line": 0, "why": "no_text"})
        return out
    text = text.lstrip("﻿")
    by_name = {d.lower(): d for d in device_ids}
    rows = list(csv.reader(io.StringIO(text), _dialect(text[:2000])))
    header = [c.strip().lower() for c in rows[0]] if rows else []
    i_from = next((header.index(c) for c in COLUMNS_FROM if c in header), -1)
    i_to = next((header.index(c) for c in COLUMNS_TO if c in header), -1)
    if i_from < 0 or i_to < 0 or i_from == i_to:
        out["problems"].append({"line": 1, "why": "needs_columns_from_and_to"})
        return out
    seen: set[tuple[str, str]] = set()
    for n, row in enumerate(rows[1:ROWS_MAX + 1], 2):
        if not any(c.strip() for c in row):
            continue
        if len(row) <= max(i_from, i_to):
            out["problems"].append({"line": n, "why": "short_row"})
            continue
        a, b = by_name.get(row[i_from].strip().lower()), by_name.get(row[i_to].strip().lower())
        if a is None or b is None:
            out["problems"].append({"line": n, "why": "unknown_device", "name": (row[i_from] if a is None else row[i_to]).strip()[:40]})
        elif a == b:
            out["problems"].append({"line": n, "why": "link_to_itself"})
        elif (a, b) not in seen:
            seen.add((a, b))
            out["links"].append({"from": a, "to": b})
    if len(rows) > ROWS_MAX + 1:
        out["problems"].append({"line": ROWS_MAX + 2, "why": "too_many_rows"})
    errors = check_links(out["links"], device_ids)
    out["problems"].extend({"line": 0, "why": "validator", "detail": e[:120]} for e in errors)
    out["valid"] = not out["problems"] and bool(out["links"])
    return out


def from_image(data: bytes, device_ids: set[str]) -> dict[str, Any]:
    raise NotAvailable("reading a diagram from an image or a PDF needs a vision model, which is not wired yet")
