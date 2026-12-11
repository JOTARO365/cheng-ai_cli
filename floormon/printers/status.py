"""What one printer reports, put into the same words whichever way it was asked.

Only addresses of printers on the user's own floor plans are ever asked, and only
private ones.  Everything a printer says is cleaned and cut to size.  A printer
that answers neither way is not "broken": ping decides whether it is there.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

from floormon.lan.net import is_lan_or_local
from floormon.printers import ipp, snmp

log = logging.getLogger(__name__)

FRESH_SEC = 30.0
FORCED_SEC = 5.0                  # "read again" is not repeated faster than this
TOTAL_SEC = 10.0                  # the longest one printer is waited for
WAIT_SEC = 5.0                    # then a page shows what is already known
AT_ONCE = 6
TEXT_MAX = 120

# Our problem codes; "error" stops printing, "warning" will soon or may not.
SEVERITY = {
    "jam": "error", "no_paper": "error", "no_toner": "error", "door_open": "error",
    "offline": "error", "paused": "error", "service": "error", "output_full": "error",
    "tray_missing": "error", "supply_missing": "error", "other": "warning",
    "paper_low": "warning", "toner_low": "warning", "output_nearly_full": "warning",
    "tray_empty": "warning", "maintenance_due": "warning",
}
# IPP printer-state-reasons (without -error/-warning/-report) -> our code
_REASONS = {
    "media-jam": "jam", "media-empty": "no_paper", "media-needed": "no_paper",
    "media-low": "paper_low", "toner-empty": "no_toner", "marker-supply-empty": "no_toner",
    "toner-low": "toner_low", "marker-supply-low": "toner_low", "door-open": "door_open",
    "cover-open": "door_open", "interlock-open": "door_open", "offline": "offline",
    "shutdown": "offline", "paused": "paused", "moving-to-paused": "paused",
    "output-area-full": "output_full", "output-area-almost-full": "output_nearly_full",
    "marker-waste-full": "service", "fuser-over-temp": "service",
    "fuser-under-temp": "service", "input-tray-missing": "tray_missing",
    "output-tray-missing": "tray_missing",
}
# hrPrinterDetectedErrorState, from the highest bit of the first byte
_BITS = ("paper_low", "no_paper", "toner_low", "no_toner", "door_open", "jam", "offline",
         "service", "tray_missing", "tray_missing", "supply_missing", "output_nearly_full",
         "output_full", "tray_empty", "maintenance_due")

_STATE_IPP = {3: "idle", 4: "printing", 5: "stopped"}
_STATE_SNMP = {3: "idle", 4: "printing", 5: "warming"}

_HOST_STATUS = "1.3.6.1.2.1.25.3.5.1.1"
_HOST_ERRORS = "1.3.6.1.2.1.25.3.5.1.2"
_MODEL = "1.3.6.1.2.1.25.3.2.1.3"
_PAGES = "1.3.6.1.2.1.43.10.2.1.4"
_SUPPLY_NAME = "1.3.6.1.2.1.43.11.1.1.6"
_SUPPLY_MAX = "1.3.6.1.2.1.43.11.1.1.8"
_SUPPLY_LEVEL = "1.3.6.1.2.1.43.11.1.1.9"
_PANEL = "1.3.6.1.2.1.43.16.5.1.2"
_ALERTS = "1.3.6.1.2.1.43.18.1.1.8"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+")


def text(value: object, limit: int = TEXT_MAX) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if not isinstance(value, str):
        return ""
    value = value.encode("utf-8", "replace").decode("utf-8")
    return _CONTROL.sub(" ", value).strip()[:limit]


def _problem(code: str, severity: str = "", detail: str = "") -> dict:
    return {"code": code, "severity": severity or SEVERITY[code], "text": detail}


def from_ipp(found: dict[str, list]) -> dict:
    first = lambda name: (found.get(name) or [None])[0]          # noqa: E731
    problems = []
    for raw in found.get("printer-state-reasons") or []:
        reason = text(raw, 60).lower()
        if not reason or reason == "none":
            continue
        base, _, tail = reason.rpartition("-")
        severity = ""
        if tail in ("error", "warning", "report") and base:
            reason, severity = base, "error" if tail == "error" else "warning"
        code = _REASONS.get(reason, "other")
        problems.append(_problem(code, severity, reason if code == "other" else ""))
    supplies = []
    levels = found.get("marker-levels") or []
    for index, name in enumerate(found.get("marker-names") or []):
        level = levels[index] if index < len(levels) else None
        supplies.append({"name": text(name, 60), "percent":
                         level if type(level) is int and 0 <= level <= 100 else None})
    jobs = first("queued-job-count")
    return {"model": text(first("printer-make-and-model")),
            "state": _STATE_IPP.get(first("printer-state"), "unknown"),
            "problems": problems, "supplies": supplies[:12],
            "jobs": jobs if type(jobs) is int and jobs >= 0 else None,
            "pages": None,
            "panel": [t for t in [text(first("printer-state-message"))] if t]}


def bits(raw: object) -> list[str]:
    if not isinstance(raw, bytes):
        return []
    found = []
    for index, code in enumerate(_BITS):
        byte, offset = divmod(index, 8)
        if byte < len(raw) and raw[byte] & (0x80 >> offset) and code not in found:
            found.append(code)
    return found


def ask_snmp(host: str, community: str, *, port: int = snmp.PORT, timeout: float = 1.0) -> dict | None:
    """The printer's report over SNMP, or None if it does not answer."""
    try:
        with snmp.Session(host, community, port=port, timeout=timeout) as session:
            state = session.walk(_HOST_STATUS, 1)
            errors = session.walk(_HOST_ERRORS, 1)
            report = {"model": "", "problems": [], "supplies": [], "jobs": None, "pages": None,
                      "panel": [],
                      "state": _STATE_SNMP.get(state[0][1] if state else None, "unknown")}
            answered = bool(state or errors)
            try:
                report["problems"] = [_problem(c) for c in bits(errors[0][1] if errors else b"")]
                model = session.walk(_MODEL, 1)
                report["model"] = text(model[0][1]) if model else ""
                pages = session.walk(_PAGES, 1)
                if pages and type(pages[0][1]) is int and pages[0][1] >= 0:
                    report["pages"] = pages[0][1]
                names = session.walk(_SUPPLY_NAME, 8)
                sizes = dict(session.walk(_SUPPLY_MAX, 8))
                levels = dict(session.walk(_SUPPLY_LEVEL, 8))
                for key, name in names:
                    size, level = sizes.get(key), levels.get(key)
                    percent = (round(100 * level / size) if type(size) is int and size > 0
                               and type(level) is int and 0 <= level <= size else None)
                    report["supplies"].append({"name": text(name, 60), "percent": percent})
                report["panel"] = [t for t in (text(v) for _, v in session.walk(_PANEL, 4)) if t]
                report["panel"] += [t for t in (text(v) for _, v in session.walk(_ALERTS, 4))
                                    if t and t not in report["panel"]]
                answered = answered or bool(names or model)
            except snmp.SnmpError:       # part of the report is better than none
                pass
            return report if answered else None
    except (snmp.SnmpError, OSError):
        return None


def merge(by_ipp: dict | None, by_snmp: dict | None) -> dict | None:
    """One report.  What one way leaves out, the other may fill in."""
    sources = [(name, r) for name, r in (("ipp", by_ipp), ("snmp", by_snmp)) if r]
    if not sources:
        return None
    reports = [r for _, r in sources]
    pick = lambda key, empty: next((r[key] for r in reports if r[key] not in (empty, None)), empty)  # noqa: E731
    problems: dict = {}
    for report in reports:
        for problem in report["problems"]:
            key = (problem["code"], problem["text"])
            if key not in problems or problem["severity"] == "error":
                problems[key] = problem
    return {"via": [name for name, _ in sources], "model": pick("model", ""),
            "state": pick("state", "unknown"),
            "problems": sorted(problems.values(), key=lambda p: p["severity"] != "error"),
            "supplies": pick("supplies", []), "jobs": pick("jobs", None),
            "pages": pick("pages", None), "panel": pick("panel", [])}


def community() -> str:
    """FM_SNMP_COMMUNITY, "public" unless set; set it to nothing to leave SNMP off."""
    return os.environ.get("FM_SNMP_COMMUNITY", "public")


def read(host: str) -> dict | None:
    """Ask both ways at once.  None when the printer answers neither."""
    if not is_lan_or_local(host):
        return None
    word = community()
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        over_ipp = pool.submit(ipp.ask, host)
        over_snmp = pool.submit(ask_snmp, host, word) if word else None
        try:
            found = over_ipp.result(timeout=TOTAL_SEC)
        except Exception as exc:  # noqa: BLE001 - a strange device must not break the page
            log.warning("printer %s: IPP failed: %s", host, type(exc).__name__)
            found = None
        try:
            other = over_snmp.result() if over_snmp else None
        except Exception as exc:  # noqa: BLE001
            log.warning("printer %s: SNMP failed: %s", host, type(exc).__name__)
            other = None
    finally:
        pool.shutdown(wait=False)                # a printer still trickling is left behind
    return merge(from_ipp(found) if found else None, other)


class Printers:
    """Reports kept for a short while, so pages do not flood the printers."""

    def __init__(self, rows: Callable[[], list[dict]], reader: Callable[[str], dict | None] = read,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._rows = rows                     # monitored devices (monitor_api rows)
        self._reader = reader
        self._clock = clock
        self._lock = threading.Lock()         # one round of reading at a time
        self._kept: dict[str, tuple[float, dict | None, str]] = {}

    def _targets(self) -> list[dict]:
        return [d for d in self._rows()
                if d.get("source") == "user" and d.get("kind") == "printer"]

    def listed(self, *, again: bool = False, device_id: str = "") -> list[dict]:
        """Every printer on the user's floors with what it last said.  Blocking."""
        found = [d for d in self._targets() if not device_id or d["id"] == device_id]
        addresses = {d["ip"] for d in found if d["ip"] and is_lan_or_local(d["ip"])}
        mine = self._lock.acquire(timeout=WAIT_SEC)    # waiting for ever would use up the worker threads
        try:
            now, limit = self._clock(), FORCED_SEC if again else FRESH_SEC
            due = sorted(a for a in addresses
                         if a not in self._kept or now - self._kept[a][0] >= limit) if mine else []
            if due:
                with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
                    for address, report in zip(due, pool.map(self._reader, due)):
                        self._kept[address] = (self._clock(), report,
                                               datetime.now(timezone.utc).isoformat())
            shown = []
            for d in found:
                kept = self._kept.get(d["ip"]) if d["ip"] in addresses else None
                shown.append({"device_id": d["id"], "name": d["name"], "room": d["room"],
                              "floor_id": d["floor_id"], "floor": d["floor"], "ip": d["ip"],
                              "online": d["status"], "askable": d["ip"] in addresses,
                              "report": kept[1] if kept else None,
                              "checked_at": kept[2] if kept else ""})
            return shown
        finally:
            if mine:
                self._lock.release()

    def annotate(self, rows: list[dict]) -> list[dict]:
        """The device rows with a short "note" on each printer that reports something."""
        notes = {p["device_id"]: summary(p["report"]) for p in self.listed()}
        return [{**d, "note": notes[d["id"]]} if notes.get(d["id"]) else d for d in rows]


def summary(report: dict | None) -> str:
    """One English line for the AI's status text."""
    if not report:
        return ""
    parts = [f"printer reports {report['state']}"]
    parts += [f"{p['code']}{' ' + p['text'] if p['text'] else ''} ({p['severity']})"
              for p in report["problems"][:5]]
    parts += [f"{s['name']} {s['percent']}%" for s in report["supplies"][:6]
              if s["percent"] is not None]
    if report["panel"]:
        parts.append("panel: " + " / ".join(report["panel"][:2]))
    return "; ".join(parts)
