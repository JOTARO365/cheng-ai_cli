"""Tell IT when the system itself is in trouble: one incident per bad check, then quiet for a day.

The incident (detail kind "system_health") says which check and the numbers; it fixes nothing.  A check
that goes back to ok, and is bad again later, may open a new one after the quiet time.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

EVERY_SEC = 300.0
QUIET = timedelta(hours=24)


class HealthWatch:
    def __init__(self, store: Any, look: Callable[[], dict], *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._store = store
        self._look = look
        self._now = clock
        self._told: dict[str, datetime] = {}

    def look(self) -> list[dict]:
        """Run the checks; open an incident for each bad one not told about in the last day.  Returns what was opened."""
        report = self._look()
        now = self._now()
        bad_now = {c["id"] for c in report["checks"] if c["state"] == "bad"}
        for gone in [k for k in self._told if k not in bad_now]:
            self._told.pop(gone)                                   # it recovered: a later failure is news again
        made = []
        for check in report["checks"]:
            if check["state"] != "bad":
                continue
            told = self._told.get(check["id"])
            if told is not None and now - told < QUIET:
                continue
            summary = f"System health: {check['id']} is bad ({check['code'] or 'bad'})"
            detail = {"kind": "system_health", "check": check["id"], "code": check["code"], "value": check["value"], "at": report["at"]}
            incident = self._store.open_incident(summary, [], None, None, detail)
            self._told[check["id"]] = now
            made.append({"check": check["id"], "incident": str(incident)})
        return made


async def watch_health(watch: HealthWatch, every: float = EVERY_SEC) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(watch.look)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            log.warning("health: look failed: %s", type(exc).__name__)
