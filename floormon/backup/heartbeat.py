"""Backup heartbeat (T-45): each backup job reports when it ran, how big the result was and whether it worked; this module says what is wrong.
It judges only what it was told: a job that never reports is "silent", not "fine".  Findings: silent / late / failed / size_odd, and restore_test_overdue
when nobody has proved a restore recently.  In memory here; the PostgreSQL tables `fm_backup_heartbeat` and `fm_restore_test` are not built."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Callable

HISTORY = 10                     # sizes of the last runs that make the "usual" size
SIZE_LOW, SIZE_HIGH = 0.5, 2.0   # outside half..double of the usual size is odd
MIN_RUNS_FOR_SIZE = 3
SKEW = timedelta(minutes=10)


class HeartbeatError(ValueError):
    pass


@dataclass(frozen=True)
class Job:
    name: str
    every: timedelta             # how often it should run
    grace: timedelta = timedelta(hours=2)


class Heartbeats:
    def __init__(self, jobs: list[Job], *, restore_test_every: timedelta = timedelta(days=90), clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), store: object | None = None) -> None:
        if (not jobs or not all(isinstance(j, Job) and isinstance(j.name, str) and isinstance(j.every, timedelta) and isinstance(j.grace, timedelta) for j in jobs)
                or len({j.name for j in jobs}) != len(jobs) or any(j.every <= timedelta(0) or j.grace < timedelta(0) for j in jobs)
                or not isinstance(restore_test_every, timedelta) or restore_test_every <= timedelta(0)):
            raise HeartbeatError("jobs_bad")
        self._clock = clock
        self._jobs = {j.name: j for j in jobs}
        self._runs: dict[str, list[tuple[datetime, int, bool]]] = {j.name: [] for j in jobs}
        self._restore_tests: list[tuple[datetime, bool]] = []
        self.restore_test_every = restore_test_every
        self._store = store                                         # None = memory only; a store (heartbeat_pg) keeps the history across restarts
        if store is not None:
            for name in self._jobs:
                self._runs[name] = store.load_runs(name)
            self._restore_tests = store.load_restores()

    def report(self, name: object, at: datetime, size: object, ok: object) -> None:
        if not isinstance(name, str) or name not in self._jobs:
            raise HeartbeatError("unknown_job")                     # a report from a job nobody listed is refused, not added
        if not isinstance(at, datetime) or at.tzinfo is None or isinstance(size, bool) or not isinstance(size, int) or size < 0 or not isinstance(ok, bool):
            raise HeartbeatError("report_bad")
        if at > self._clock() + SKEW:
            raise HeartbeatError("report_from_the_future")             # a wrong clock or a forged report must not hide a backup that stopped
        for old_at, old_size, old_ok in self._runs[name]:
            if old_at == at:
                if (old_size, old_ok) == (size, ok):
                    return                                           # the same report again: nothing to do
                raise HeartbeatError("report_conflict")              # the same moment with other numbers: the first one stands (the database keeps it too)
        if self._store is not None:
            self._store.save_run(name, at, size, ok)                # written before it is remembered: a failed write is an error, not a silent gap
        self._runs[name] = sorted([r for r in self._runs[name] if r[0] != at] + [(at, size, ok)], key=lambda r: r[0])[-50:]          # the newest 50 by time, not by the order they arrived

    def restore_test(self, at: datetime, passed: bool) -> None:
        if not isinstance(at, datetime) or at.tzinfo is None or not isinstance(passed, bool):
            raise HeartbeatError("report_bad")
        if at > self._clock() + SKEW:
            raise HeartbeatError("report_from_the_future")
        for old_at, old_passed in self._restore_tests:
            if old_at == at:
                if old_passed == passed:
                    return
                raise HeartbeatError("report_conflict")
        if self._store is not None:
            self._store.save_restore(at, passed)
        self._restore_tests = sorted([r for r in self._restore_tests if r[0] != at] + [(at, passed)], key=lambda r: r[0])[-50:]       # newest 50 by time; one report per moment (a repeat replaces, it does not count twice)

    def findings(self, now: datetime) -> list[dict]:
        if not isinstance(now, datetime):
            raise HeartbeatError("report_bad")
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        out: list[dict] = []
        for name, job in self._jobs.items():
            runs = self._runs[name]
            if not runs:
                out.append({"job": name, "kind": "silent", "why": "never reported"})
                continue
            last_at, last_size, last_ok = max(runs, key=lambda r: r[0])
            if now - last_at > job.every + job.grace:
                out.append({"job": name, "kind": "late", "since": last_at.isoformat(), "hours": round((now - last_at).total_seconds() / 3600, 1)})
            if not last_ok:
                out.append({"job": name, "kind": "failed", "at": last_at.isoformat()})
            earlier = [s for _, s, ok in sorted(runs, key=lambda r: r[0])[:-1] if ok][-HISTORY:]
            if last_ok and len(earlier) >= MIN_RUNS_FOR_SIZE:
                usual = median(earlier)
                if usual > 0 and not SIZE_LOW * usual <= last_size <= SIZE_HIGH * usual:
                    out.append({"job": name, "kind": "size_odd", "usual": int(usual), "last": last_size})
                elif usual == 0 and last_size > 0:
                    out.append({"job": name, "kind": "size_odd", "usual": 0, "last": last_size})
                elif usual == 0:
                    out.append({"job": name, "kind": "always_empty"})           # every run produced nothing: a backup of nothing
        if self._restore_tests:
            last_at, last_passed = max(self._restore_tests, key=lambda r: r[0])
            if not last_passed:
                out.append({"job": "(all)", "kind": "restore_test_failed", "at": last_at.isoformat()})      # the latest proof failed: say so
        good = [t for t, passed in self._restore_tests if passed]
        if not good or now - max(good) > self.restore_test_every:
            out.append({"job": "(all)", "kind": "restore_test_overdue", "last_good": max(good).isoformat() if good else None})
        return out
