"""Making the report, saving a copy each time it is sent, and sending it on a schedule.

The schedule and the owner's unit costs are in one small JSON file (data/report/settings.json).  A scheduled
report is saved (page and spreadsheet) and a short notice goes through the channels that are set up (e-mail,
chat); the notice says where things stand and how many items need a look, and points to the page.  It is
marked as sent *before* it is sent, so it never goes twice.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.report import build, render

log = logging.getLogger(__name__)

SCHEDULES = ("off", "weekly", "monthly")
PERIODS = (7, 30, 90)
KEEP = 24
NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.(html|csv)$")
KINDS_MAX = 20
COST_MAX = 100_000_000
WATCH_SEC = 600.0
DEFAULTS = {"schedule": "off", "weekday": 0, "hour": 8, "days": 30, "lang": "th", "currency": "THB", "unit_costs": {}, "last_sent": ""}


class ReportError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _int(value: Any, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ReportError(f"bad_{name}")
    return value


class Reports:
    def __init__(self, path: Path | None, folder: Path | None, sources: dict[str, Callable[[int], Any]], *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        """*sources* maps health, insight, changes, problems, inventory and backup to functions of the number of days."""
        self._path = Path(path) if path else None
        self._folder = Path(folder) if folder else None
        self._sources = sources
        self._now = clock
        self._lock = threading.RLock()
        self._settings = dict(DEFAULTS)
        self._load()

    # ── settings ───────────────────────────────────────────────────────────
    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._settings = self._valid({**DEFAULTS, **data}, keep_sent=True)
        except (OSError, ValueError, ReportError):
            log.warning("report: the settings file could not be used; the defaults apply (the file is left as it is)")

    def _valid(self, data: dict, keep_sent: bool = False) -> dict:
        if data["schedule"] not in SCHEDULES or data["days"] not in PERIODS or data["lang"] not in render.TEXT:
            raise ReportError("bad_settings")
        costs = data["unit_costs"]
        if not isinstance(costs, dict) or len(costs) > KINDS_MAX:
            raise ReportError("bad_unit_costs")
        clean = {}
        for kind, amount in costs.items():
            if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,19}", kind):
                raise ReportError("bad_unit_costs")
            clean[kind] = _int(amount, 0, COST_MAX, "unit_costs")
        currency = data["currency"]
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z฿$€£¥]{1,8}", currency):
            raise ReportError("bad_currency")
        sent = data["last_sent"] if keep_sent else self._settings["last_sent"]
        return {"schedule": data["schedule"], "weekday": _int(data["weekday"], 0, 6, "weekday"), "hour": _int(data["hour"], 0, 23, "hour"),
                "days": data["days"], "lang": data["lang"], "currency": currency, "unit_costs": clean, "last_sent": sent}

    def settings(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._settings))

    def change(self, fields: object) -> dict:
        if not isinstance(fields, dict):
            raise ReportError("bad_request")
        with self._lock:
            merged = {**self._settings, **{k: v for k, v in fields.items() if k in DEFAULTS and k != "last_sent"}}
            self._settings = self._valid(merged)
            self._save()
            return self.settings()

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_name(self._path.name + f".new{os.getpid()}")
        try:
            temp.write_text(json.dumps(self._settings, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temp, self._path)
        finally:
            temp.unlink(missing_ok=True)

    # ── making ─────────────────────────────────────────────────────────────
    def make(self, days: int | None = None) -> dict:
        settings = self.settings()
        chosen = settings["days"] if days is None else days
        if chosen not in PERIODS:
            raise ReportError("bad_days")
        pick = lambda name: (lambda: self._sources[name](chosen)) if name in self._sources else None   # noqa: E731
        return build.build(now=self._now(), days=chosen, health=pick("health"), insight=pick("insight"), changes=pick("changes"),
                           problems=pick("problems"), inventory=pick("inventory"), backup=pick("backup"),
                           costs={"unit_costs": settings["unit_costs"], "currency": settings["currency"]})

    # ── sending ────────────────────────────────────────────────────────────
    def _is_due(self, local: datetime, settings: dict) -> bool:
        today = local.date().isoformat()
        if settings["schedule"] == "off" or local.hour < settings["hour"] or settings["last_sent"] == today:
            return False
        if settings["schedule"] == "weekly":
            return local.weekday() == settings["weekday"]
        return local.day == 1

    def due(self) -> tuple[str, dict] | None:
        """(notice kind, its numbers) when the schedule says so; the report is saved and marked as sent."""
        with self._lock:
            local = self._now().astimezone()
            if not self._is_due(local, self._settings):
                return None
            self._settings = {**self._settings, "last_sent": local.date().isoformat()}      # before sending: never twice
            self._save()
            settings = dict(self._settings)
        report = self.make()
        self._keep(local.date().isoformat(), report, settings["lang"])
        attention = sum(line["state"] in ("warn", "bad") for section in report["sections"].values() for line in section)
        return "exec_report", {"days": report["days"], "overall": report["overall"], "attention": attention, "date": local.strftime("%d/%m")}

    def _keep(self, stamp: str, report: dict, lang: str) -> None:
        if self._folder is None:
            return
        self._folder.mkdir(parents=True, exist_ok=True)
        (self._folder / f"{stamp}.html").write_text(render.to_html(report, lang), encoding="utf-8")
        (self._folder / f"{stamp}.csv").write_text(render.to_csv(report, lang), encoding="utf-8")
        files = sorted(p for p in self._folder.iterdir() if NAME.match(p.name))
        for old in files[:-KEEP * 2]:
            old.unlink(missing_ok=True)

    def saved(self) -> list[str]:
        if self._folder is None or not self._folder.is_dir():
            return []
        return sorted((p.name for p in self._folder.iterdir() if NAME.match(p.name)), reverse=True)

    def read_saved(self, name: object) -> str:
        """A saved copy by its name; only names this class made are accepted."""
        if not isinstance(name, str) or not NAME.match(name) or self._folder is None:
            raise ReportError("not_found", 404)
        path = self._folder / name
        if not path.is_file():
            raise ReportError("not_found", 404)
        return path.read_text(encoding="utf-8")


async def watch_report(reports: Reports, can_tell: Callable[[], bool], tell: Callable[[str, dict], Any], every: float = WATCH_SEC) -> None:
    """Send the scheduled report while the server runs.  Nothing is marked while nobody can be told."""
    while True:
        await asyncio.sleep(every)
        try:
            if await asyncio.to_thread(can_tell):
                due = await asyncio.to_thread(reports.due)
                if due:
                    await tell(*due)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            log.warning("report: the scheduled report failed: %s", type(exc).__name__)
